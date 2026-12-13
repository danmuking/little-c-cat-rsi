from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class DiffCheckResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    added: int = 0
    removed: int = 0


def _strip_dot_slash(path_str: str) -> str:
    s = path_str.strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert a POSIX glob (supporting **, *, ?) to a regex matching relative POSIX paths."""
    p = _strip_dot_slash(pattern)
    out: list[str] = ["^"]
    i = 0
    n = len(p)
    while i < n:
        if p[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif p[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif p[i] == "*":
            out.append("[^/]*")
            i += 1
        elif p[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(p[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _normalize_mutable_globs(artifact_root_rel: str, mutable_globs: list[str]) -> list[re.Pattern[str]]:
    prefix = _strip_dot_slash(artifact_root_rel).rstrip("/")
    patterns: list[re.Pattern[str]] = []
    for raw in mutable_globs:
        g = _strip_dot_slash(raw)
        if prefix and g.startswith(prefix + "/"):
            g = g[len(prefix) + 1 :]
        elif prefix and g == prefix:
            g = "**"
        patterns.append(_glob_to_regex(g))
    return patterns


def _git(args: list[str], *, cwd: Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "rsi-core")
    env.setdefault("GIT_AUTHOR_EMAIL", "rsi-core@local")
    env.setdefault("GIT_COMMITTER_NAME", "rsi-core")
    env.setdefault("GIT_COMMITTER_EMAIL", "rsi-core@local")
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        check=check,
    )


class ArtifactRepo:
    """Manages an isolated git repository under .rsi/artifact.git and candidate worktrees."""

    def __init__(self, state_dir: Path, artifact_source: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.artifact_source = artifact_source.resolve()
        self.git_dir = self.state_dir / "artifact.git"
        self.worktrees_dir = self.state_dir / "worktrees"

    def ensure_initialized(self) -> str:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        if self.git_dir.exists():
            return self.resolve_ref("seed")

        _git(["init", "--bare", str(self.git_dir)], cwd=self.state_dir)
        with tempfile.TemporaryDirectory(prefix="rsi-seed-", dir=str(self.state_dir)) as tmp:
            tmp_path = Path(tmp) / "seed"
            shutil.copytree(
                self.artifact_source,
                tmp_path,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".rsi"),
            )
            _git(["init", "-b", "main"], cwd=tmp_path)
            _git(["add", "-A"], cwd=tmp_path)
            _git(["commit", "-m", "seed: initial artifact snapshot"], cwd=tmp_path)
            sha = _git(["rev-parse", "HEAD"], cwd=tmp_path).stdout.strip()
            _git(["remote", "add", "origin", str(self.git_dir)], cwd=tmp_path)
            _git(["push", "origin", "HEAD:refs/heads/main"], cwd=tmp_path)

        _git(["--git-dir", str(self.git_dir), "tag", "-f", "seed", sha], cwd=self.state_dir)
        _git(["--git-dir", str(self.git_dir), "tag", "-f", "champion", sha], cwd=self.state_dir)
        return sha

    def resolve_ref(self, ref: str) -> str:
        return _git(["--git-dir", str(self.git_dir), "rev-parse", f"{ref}^{{commit}}"], cwd=self.state_dir).stdout.strip()

    def get_champion_sha(self) -> str:
        return self.resolve_ref("champion")

    def create_worktree(self, round_id: str, parent_ref: str) -> Path:
        self.remove_worktree(round_id)
        wt_path = self.worktrees_dir / round_id
        wt_path.parent.mkdir(parents=True, exist_ok=True)
        _git(
            ["--git-dir", str(self.git_dir), "worktree", "add", "--detach", str(wt_path), parent_ref],
            cwd=self.state_dir,
        )
        return wt_path

    def remove_worktree(self, round_id: str) -> None:
        wt_path = self.worktrees_dir / round_id
        if self.git_dir.exists():
            _git(
                ["--git-dir", str(self.git_dir), "worktree", "remove", "--force", str(wt_path)],
                cwd=self.state_dir,
                check=False,
            )
            _git(["--git-dir", str(self.git_dir), "worktree", "prune"], cwd=self.state_dir, check=False)
        if wt_path.exists():
            shutil.rmtree(wt_path, ignore_errors=True)

    def remove_round_worktrees(self, round_id: str) -> None:
        """Remove the bare round worktree and any Harness² candidate/composed worktrees (round_id-*)."""
        self.remove_worktree(round_id)
        if self.worktrees_dir.is_dir():
            prefix = f"{round_id}-"
            for entry in list(self.worktrees_dir.iterdir()):
                if entry.name.startswith(prefix):
                    self.remove_worktree(entry.name)

    def validate_mutable_diff(
        self,
        worktree: Path,
        artifact_root_rel: str,
        mutable_globs: list[str],
        *,
        parent_ref: str | None = None,
    ) -> DiffCheckResult:
        wt_root = worktree.resolve()
        patterns = _normalize_mutable_globs(artifact_root_rel, mutable_globs)
        violations: list[str] = []

        if parent_ref is not None:
            expected_sha = self.resolve_ref(parent_ref)
            actual_head = _git(["rev-parse", "HEAD"], cwd=wt_root).stdout.strip()
            if actual_head != expected_sha:
                violations.append(
                    f"unexpected commit in worktree: HEAD is {actual_head[:7]}, expected parent {expected_sha[:7]}"
                )

        # Walk entire worktree (excluding .git) to catch any escaping symlink, even if gitignored
        for dirpath, dirnames, filenames in os.walk(wt_root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for name in list(dirnames) + list(filenames):
                full = Path(dirpath) / name
                if full.is_symlink():
                    target_real = Path(os.path.realpath(full))
                    try:
                        target_real.relative_to(wt_root)
                    except ValueError:
                        rel_str = PurePosixPath(full.relative_to(wt_root)).as_posix()
                        violations.append(f"symlink escape outside worktree: {rel_str} -> {target_real}")

        status = _git(["status", "--porcelain", "-uall", "--ignored", "-z"], cwd=wt_root).stdout
        entries = [e for e in status.split("\0") if e]

        changed_files: list[str] = []
        untracked_files: set[str] = set()
        ignored_files: set[str] = set()
        idx = 0
        while idx < len(entries):
            entry = entries[idx]
            xy = entry[:2]
            rel_path = entry[3:]
            changed_files.append(rel_path)
            if xy == "??":
                untracked_files.add(rel_path)
            elif xy == "!!":
                ignored_files.add(rel_path)
            # Renames/copies emit an extra NUL-separated source path
            if "R" in xy or "C" in xy:
                idx += 1
                if idx < len(entries):
                    changed_files.append(entries[idx])
            idx += 1

        unique_files = sorted(set(changed_files))

        for rel in unique_files:
            posix_rel = PurePosixPath(rel).as_posix()
            if rel in ignored_files:
                violations.append(f"ignored/untracked file in worktree: {posix_rel}")
                continue

            # Check mutable glob match
            if not any(pat.match(posix_rel) for pat in patterns):
                violations.append(f"out of mutable scope: {posix_rel}")

        # Count added/removed lines for tracked diffs + untracked files
        added = 0
        removed = 0
        numstat = _git(["diff", "--numstat", "HEAD"], cwd=wt_root).stdout
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                a_str, r_str = parts[0], parts[1]
                if a_str.isdigit():
                    added += int(a_str)
                if r_str.isdigit():
                    removed += int(r_str)
        for rel in untracked_files:
            full = wt_root / rel
            if full.is_file() and not full.is_symlink():
                try:
                    added += len(full.read_text(encoding="utf-8", errors="ignore").splitlines())
                except OSError:
                    pass

        return DiffCheckResult(
            ok=len(violations) == 0,
            violations=violations,
            files=unique_files,
            added=added,
            removed=removed,
        )

    def commit_candidate(self, worktree: Path, message: str) -> str:
        _git(["add", "-A"], cwd=worktree)
        _git(["commit", "-m", message], cwd=worktree)
        return _git(["rev-parse", "HEAD"], cwd=worktree).stdout.strip()

    def tag_round(self, round_id: str, sha: str) -> None:
        _git(["--git-dir", str(self.git_dir), "tag", "-f", round_id, sha], cwd=self.state_dir)

    def set_champion(self, sha: str) -> None:
        _git(["--git-dir", str(self.git_dir), "tag", "-f", "champion", sha], cwd=self.state_dir)

    def export_ref(self, ref: str, dest: Path) -> None:
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        sha = self.resolve_ref(ref)
        proc = subprocess.run(
            ["git", "--git-dir", str(self.git_dir), "archive", sha],
            capture_output=True,
            check=True,
        )
        subprocess.run(["tar", "-x", "-C", str(dest)], input=proc.stdout, check=True)
