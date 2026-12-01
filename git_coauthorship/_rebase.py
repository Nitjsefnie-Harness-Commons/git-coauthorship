"""The --recent rebase."""
import os
import subprocess
import sys

if __package__:
    from ._trailers import messages, with_trailer
else:  # loaded by path
    from _trailers import messages, with_trailer


def recent_range(n, stop_full, newer):
    if n < 0 or n == 0 and stop_full is None:  # 0 beside --stop-at rewrites nothing
        _refuse(f"--recent {n}: N must be at least 1.")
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
    if any(os.path.exists(p) for p in _git("rev-parse", "--git-path", "rebase-merge",
                                           "--git-path", "rebase-apply").split("\n")):
        _refuse("a rebase is already in progress; finish or abort it first.")
    chain = _git("rev-list", "--first-parent", "--parents", f"--max-count={n}", "HEAD").split("\n")
    merge = next((line[:7] for line in chain if line.count(" ") > 1), None)
    if merge:
        _refuse(f"--recent {n} reaches merge commit {merge}; a range holding a merge is refused.")
    if len(chain) < n:
        _refuse(f"--recent {n} exceeds the {len(chain)} commits of the current branch.")
    return n


def _git(*args):
    return subprocess.check_output(["git", *args], timeout=120).decode().strip()


def _refuse(why):
    print(f"ERROR: {why}")
    sys.exit(1)


def _restore(tip):
    # Runs before main() pops the auto-stash, so the stash lands on this tree.
    subprocess.run(["git", "rebase", "--abort"], capture_output=True, check=False, timeout=120)
    subprocess.run(["git", "reset", "-q", "--hard", tip], check=True, timeout=120)
    print(f"[rebase] The branch is back at {tip[:7]}.")


def _paths(*args):
    out = subprocess.check_output(["git", *args], timeout=120)
    return {os.fsdecode(p) for p in out.split(b"\0") if p}


def rebase_recent(n, trailer, trailers, sidecar):
    """Untracked files stay in place for the rebase except the ones a commit of
    the last n adds, changes or deletes: git will not check those out over them,
    so just they are stashed meanwhile and put back, ahead of main()'s own pop."""
    clash = sorted(_paths("ls-files", "-z", "--others", "--exclude-standard")
                   & _paths("log", "-z", "--relative", "--no-renames", "--name-only", "--format=", f"--max-count={n}"))
    if clash:
        subprocess.run(["git", "stash", "push", "-q", "-u", "-m", "reauthor untracked", "--", *clash], check=True, timeout=120)
    try:
        _rebase_recent(n, trailer, trailers, sidecar)
    finally:
        if clash:
            subprocess.run(["git", "stash", "pop", "-q"], check=True, timeout=120)


def _rebase_recent(n, trailer, trailers, sidecar):
    tip = _git("rev-parse", "HEAD")
    commits = _git("log", "--reverse", "--format=%H", f"--max-count={n}").split("\n")
    root = subprocess.run(["git", "rev-parse", "-q", "--verify", f"HEAD~{n}"],
                          capture_output=True, check=False, timeout=120).returncode != 0

    trailer_by_hash = trailers()
    texts = messages(f"--max-count={n}")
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
    try:
        result = subprocess.run(["git", "rebase", "-i", "--root" if root else f"HEAD~{n}"],
                                check=False, env=env)
    except KeyboardInterrupt:  # an interrupted rebase stops with pending steps that read files main() is about to remove
        _restore(tip)
        raise
    if result.returncode != 0:
        print("ERROR: rebase failed.")
        _restore(tip)
        sys.exit(1)
    # A commit-msg hook can strip the trailer from a "done" amend.
    after = trailers()
    missing = [c for c in _git("log", "--format=%H", f"--max-count={n}").split()
               if after.get(c) is None]
    if missing:
        print(f"ERROR: --recent left {len(missing)} commit(s) without a parsed "
              f"co-author trailer: {' '.join(c[:7] for c in missing)}")
        _restore(tip)
        sys.exit(1)
