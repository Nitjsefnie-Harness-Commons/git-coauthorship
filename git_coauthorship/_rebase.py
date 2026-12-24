"""The --recent rebase."""
import argparse
import os
import stat
import subprocess
import sys

if __package__:
    from ._trailers import messages, with_trailer
else:  # loaded by path
    from _trailers import messages, with_trailer


class RecentCount(argparse.Action):
    """Parses N; type=int would also apply to NAME and EMAIL."""

    def __call__(self, parser, namespace, values: list[str], option_string=None):
        n, *identity = values
        try:
            setattr(namespace, self.dest, [int(n), *identity])
        except ValueError as exc:
            raise argparse.ArgumentError(self, f"invalid int value: {n!r}") from exc


def recent_range(n, stop_full, newer):
    if n < 0 or n == 0 and stop_full is None:  # 0 beside --stop-at rewrites nothing
        _refuse(f"--recent {n}: N must be at least 1.")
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


def _paths(top, *args):
    out = subprocess.check_output(["git", "-C", top, *args], timeout=120)
    return {os.fsdecode(p) for p in out.split(b"\0") if p}


def _dirs(path):
    parts = path.split("/")
    return {"/".join(parts[:i]) for i in range(1, len(parts))}


def _outputs(paths_at):
    logs = set()
    for fd in (1, 2):
        try:
            st = os.fstat(fd)
        except OSError:  # closed: no file
            continue
        if stat.S_ISREG(st.st_mode):
            logs.add((st.st_dev, st.st_ino))
    if not logs:
        return []
    top = _git("rev-parse", "--show-toplevel")
    found = []
    for path in sorted(paths_at(top)):
        try:
            st = os.lstat(os.path.join(top, path))
        except OSError:
            continue
        if (st.st_dev, st.st_ino) in logs:
            found.append(path)
    return found


def output_excludes():
    return [":(top,exclude,literal)" + path for path in _outputs(
        lambda top: _paths(top, "ls-files", "-z", "--others", "--exclude-standard"))]


def refuse_lost_output(n):
    if subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, check=False, timeout=120).returncode:
        _refuse("there is no work tree here (a bare repository, or a directory inside .git); "
                "run this in a clone or worktree that has one.")

    # The run moves a tracked file (auto-stash) or one the last n commits write.
    def paths(top):
        found = _paths(top, "ls-files", "-z")
        if n:  # even ignored: only a fast-forwarded first pick spares one (--recent 1); --recent 2 deletes it
            touched = _paths(top, "log", "-z", "--no-renames", "--name-only", "--format=", f"--max-count={n}")
            walked = {os.path.relpath(os.path.join(root, name), top).replace(os.sep, "/")
                      for t in touched for root, _, names in os.walk(os.path.join(top, t)) for name in names}
            found |= touched | set().union(*map(_dirs, touched)) | walked
        return found
    lost = _outputs(paths)
    if lost:
        _refuse(f"this run's output goes to {lost[0]!r}, which the run would move away; "
                "send it to a file outside the work tree.")


def _git(*args):
    return subprocess.check_output(["git", *args], timeout=120).decode().strip()


def _refuse(why):
    print(f"ERROR: {why}")
    sys.exit(1)


def restore(tip):
    # Runs before main() pops the auto-stash, so the stash lands on this tree.
    try:
        subprocess.run(["git", "rebase", "--abort"], capture_output=True, check=False, timeout=120)
        reset = subprocess.run(["git", "reset", "-q", "--hard", tip], capture_output=True, text=True, check=False, timeout=120)
        why = reset.returncode and (reset.stderr.strip() or f"git reset exited {reset.returncode}")
        if why and subprocess.run(["git", "cat-file", "-e", tip + "^{commit}"], capture_output=True, check=False, timeout=120).returncode:
            why = "an earlier --all-refs pass already rewrote every ref and pruned it"
    except (OSError, subprocess.SubprocessError) as exc:
        why = str(exc)
    if why:
        print(f"ERROR: the branch could not be put back at {tip[:7]}: {why}")
        return False
    print(f"[rebase] The branch is back at {tip[:7]}.")
    return True


def rebase_recent(n, trailer, trailers, sidecar):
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
    except KeyboardInterrupt:  # no stopped rebase is left
        restore(tip)
        raise
    if result.returncode != 0:
        print("ERROR: rebase failed.")
        restore(tip)
        sys.exit(1)
    # A commit-msg hook can strip the trailer from a "done" amend.
    after = trailers()
    missing = [c for c in _git("log", "--format=%H", f"--max-count={n}").split()
               if after.get(c) is None]
    if missing:
        print(f"ERROR: --recent left {len(missing)} commit(s) without a parsed "
              f"co-author trailer: {' '.join(c[:7] for c in missing)}")
        restore(tip)
        sys.exit(1)
    return tip
