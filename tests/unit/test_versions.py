from __future__ import annotations

import os
from pathlib import Path

from rsi.versions import ArtifactRepo


def _make_artifact_source(tmp_path: Path) -> Path:
    src = tmp_path / "artifact"
    (src / "src").mkdir(parents=True)
    (src / "parser.py").write_text("print('v0')\n", encoding="utf-8")
    (src / "src" / "rules.py").write_text("RULES = []\n", encoding="utf-8")
    (src / "locked.py").write_text("LOCKED = True\n", encoding="utf-8")
    return src


def test_init_creates_managed_repo_without_nested_git_in_source(tmp_path: Path) -> None:
    src = _make_artifact_source(tmp_path)
    state_dir = tmp_path / ".rsi"
    repo = ArtifactRepo(state_dir=state_dir, artifact_source=src)

    seed_sha = repo.ensure_initialized()
    assert len(seed_sha) >= 7
    assert not (src / ".git").exists()
    assert (state_dir / "artifact.git").is_dir()
    assert repo.get_champion_sha() == seed_sha


def test_validate_mutable_diff_allows_in_scope_and_counts_lines(tmp_path: Path) -> None:
    src = _make_artifact_source(tmp_path)
    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    wt = repo.create_worktree("r-0001", seed_sha)
    (wt / "src" / "rules.py").write_text("RULES = ['a', 'b']\nEXTRA = 1\n", encoding="utf-8")

    check = repo.validate_mutable_diff(wt, "artifact/", ["artifact/src/**"])
    assert check.ok is True
    assert check.violations == []
    assert check.files == ["src/rules.py"]
    assert check.added == 2
    assert check.removed == 1


def test_validate_mutable_diff_rejects_out_of_scope_modified_and_untracked_files(tmp_path: Path) -> None:
    src = _make_artifact_source(tmp_path)
    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    wt = repo.create_worktree("r-0002", seed_sha)
    (wt / "locked.py").write_text("LOCKED = False\n", encoding="utf-8")
    check1 = repo.validate_mutable_diff(wt, "artifact/", ["artifact/src/**"])
    assert check1.ok is False
    assert any("locked.py" in v for v in check1.violations)

    wt2 = repo.create_worktree("r-0003", seed_sha)
    (wt2 / "sneaky.py").write_text("x = 1\n", encoding="utf-8")
    check2 = repo.validate_mutable_diff(wt2, "artifact/", ["artifact/src/**"])
    assert check2.ok is False
    assert any("sneaky.py" in v for v in check2.violations)


def test_validate_mutable_diff_rejects_symlink_escape(tmp_path: Path) -> None:
    src = _make_artifact_source(tmp_path)
    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    wt = repo.create_worktree("r-0004", seed_sha)
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    os.symlink(secret, wt / "src" / "leak.txt")

    check = repo.validate_mutable_diff(wt, "artifact/", ["artifact/src/**"])
    assert check.ok is False
    assert any("symlink" in v.lower() for v in check.violations)


def test_commit_tag_and_champion_movement(tmp_path: Path) -> None:
    src = _make_artifact_source(tmp_path)
    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    wt = repo.create_worktree("r-0005", seed_sha)
    (wt / "src" / "rules.py").write_text("RULES = ['v1']\n", encoding="utf-8")
    sha = repo.commit_candidate(wt, "round r-0005")
    assert sha != seed_sha

    repo.tag_round("r-0005", sha)
    repo.set_champion(sha)
    assert repo.get_champion_sha() == sha

    exported = tmp_path / "exported"
    repo.export_ref("champion", exported)
    assert (exported / "src" / "rules.py").read_text(encoding="utf-8") == "RULES = ['v1']\n"
    repo.remove_worktree("r-0005")
    assert not wt.exists()
