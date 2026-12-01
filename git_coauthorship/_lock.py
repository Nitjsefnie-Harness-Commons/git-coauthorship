"""One run at a time per repository."""
import contextlib
import os
import subprocess
import sys
from pathlib import Path


@contextlib.contextmanager
def run_lock():
    """Hold the lock all worktrees of a repository share."""
    common = subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                     timeout=120).decode().strip()
    lock = Path(common, "reauthor.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pid = ""
        with contextlib.suppress(OSError):
            pid = lock.read_text(encoding="utf-8").strip()
        print(f"ERROR: another reauthor run (PID {pid or 'unknown'}) holds {lock}; no history was changed.\n"
              f"Wait for it to finish. If that process is gone, delete {lock} and run again.")
        sys.exit(1)
    except PermissionError as exc:
        print(f"ERROR: cannot create {lock}: {exc.strerror}; no history was changed.")
        sys.exit(1)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # Windows cannot unlink an open file
            f.write(str(os.getpid()))
        yield
    finally:
        lock.unlink()
