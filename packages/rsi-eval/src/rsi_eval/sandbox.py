from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence


def spawn_unprivileged(
    cmd: Sequence[str],
    *,
    input_bytes: bytes = b"",
    timeout: float = 10.0,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    uid: int = 65534,
    gid: int = 65534,
    require_drop: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Run a candidate command dropped to an unprivileged UID/GID (default: nobody 65534).

    Inside the frozen evaluation container (running as capability-dropped root with
    SETUID/SETGID), this drops privileges to ``nobody`` so the candidate process
    cannot read root-owned ``/eval`` or ``0600`` host-staged ``/data/split`` files.
    """
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    if require_drop and not is_root:
        raise PermissionError("spawn_unprivileged(require_drop=True) requires root privileges to drop UID")

    def _drop_privs() -> None:
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)

    preexec = _drop_privs if is_root else None
    safe_env = dict(env) if env is not None else {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"}

    return subprocess.run(
        list(cmd),
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        cwd=cwd,
        env=safe_env,
        preexec_fn=preexec,
        check=False,
    )
