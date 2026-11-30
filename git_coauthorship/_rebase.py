"""The --recent rebase."""
import os
import subprocess
import sys

if __package__:
    from ._trailers import messages, with_trailer
else:  # loaded by path
    from _trailers import messages, with_trailer


def recent_range(n, stop_full, newer):
    # Never reach --stop-at's commit: trim N to the commits after it.
    if stop_full is not None:
        if n > len(newer):
            print(
                f"[stop-at] Requested last {n} but only {len(newer)} commits are "
                f"newer than {stop_full[:7]}; trimming N to {len(newer)}."
            )
            n = len(newer)
        if n == 0:
            print("[stop-at] Nothing to rebase — HEAD is at or before stop boundary.")
    return n


def rebase_recent(n, trailer, trailers, sidecar):
    commits = subprocess.check_output(
        ["git", "log", "--reverse", "--format=%H", f"HEAD~{n}..HEAD"],
        timeout=120,
    ).decode().strip().split("\n")

    trailer_by_hash = trailers()
    texts = messages(f"HEAD~{n}..HEAD")
    lines = []
    for c in commits:
        subject = subprocess.check_output(
            ["git", "log", "-1", "--format=%s", c], timeout=120
        ).decode().strip()
        lines.append(f"pick {c} {subject}")
        if trailer_by_hash.get(c) is None:
            msg = sidecar(f"msg_{c}")
            msg.write_bytes(with_trailer(*texts[c], trailer).encode(
                "utf-8", "surrogateescape"))
            # exec runs through sh: quote the path against spaces in TEMP.
            lines.append("exec git commit --amend --allow-empty --cleanup=verbatim "
                         f'-F "{msg.as_posix()}" && rm -f "{msg.as_posix()}"')

    todo = sidecar("rebase_todo")
    todo.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Through sh too: as_posix() keeps Windows backslashes from escaping.
    env = {**os.environ, "GIT_SEQUENCE_EDITOR": f'cp "{todo.as_posix()}"'}
    result = subprocess.run(["git", "rebase", "-i", f"HEAD~{n}"],
                            check=False, env=env)
    if result.returncode != 0:
        print("ERROR: rebase failed. Resolve manually and run `git rebase --continue`.")
        sys.exit(1)
    # A commit-msg hook can strip the trailer from a "done" amend.
    after = trailers()
    missing = [c for c in subprocess.check_output(
        ["git", "log", "--format=%H", f"HEAD~{n}..HEAD"], timeout=120).decode().split()
        if after.get(c) is None]
    if missing:
        print(f"ERROR: --recent left {len(missing)} commit(s) without a parsed "
              f"co-author trailer: {' '.join(c[:7] for c in missing)}")
        sys.exit(1)
