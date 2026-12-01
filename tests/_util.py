"""Shared helpers for the git-coauthorship suites.

Not a suite itself -- run_tests.py only loads `test_*.py`.

Stdlib only and OS-agnostic: these suites run on Linux, macOS and Windows in
CI, and a POSIX-only assumption here would be a platform failure reported as a
test failure.
"""
import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from concurrent import futures
from pathlib import Path
from unittest import mock

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(_PROJECT_ROOT / "git_coauthorship")
"""The package directory. The suites load a tool by path rather than by
import so that a broken `__init__` cannot mask a tool defect as an
ImportError."""


def script(name):
    return str(_PROJECT_ROOT / "git_coauthorship" / name)


def load(path, name=None):
    """Import a tool by path without running its __main__ block."""
    name = name or ("mod_" + os.path.splitext(os.path.basename(path))[0]
                    .replace("-", "_"))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Skipped(Exception):
    """Raised by a test that cannot hold on this platform."""


def skip(reason):
    """End the running test as skipped, with a reason the log will show."""
    raise Skipped(reason)


def require_git():
    if not shutil.which("git"):
        skip("git is not available on PATH")


def git(d, *args, check=True, env=None):
    """git in `d` -> its CompletedProcess, output as text."""
    return subprocess.run(["git", "-C", d, *args], capture_output=True,
                          text=True, check=check, env=env, timeout=60)


def commit(d, message, author, committer=None):
    """Append `message` to f.txt and commit it as ("Name", "mail") `author`
    and `committer` (default: the author) -> the new commit's hash."""
    name, email = committer or author
    env = {**os.environ, "GIT_AUTHOR_NAME": author[0],
           "GIT_AUTHOR_EMAIL": author[1], "GIT_COMMITTER_NAME": name,
           "GIT_COMMITTER_EMAIL": email}
    with open(os.path.join(d, "f.txt"), "a", encoding="utf-8") as f:
        f.write(message)
    git(d, "add", "f.txt")
    git(d, "commit", "-q", "-m", message, env=env)
    return git(d, "rev-parse", "HEAD").stdout.strip()


def repo(d, messages, author, committer=None):
    """A new repository at `d` on `main`, configured as the committer, with
    one commit per message -> their hashes."""
    require_git()
    os.makedirs(d, exist_ok=True)
    name, email = committer or author
    for args in (["init", "-q"], ["checkout", "-q", "-b", "main"],
                 ["config", "user.name", name], ["config", "user.email", email],
                 ["config", "commit.gpgsign", "false"]):
        git(d, *args)
    return [commit(d, message, author, committer) for message in messages]


def stub(directory, script):
    """A POSIX-shell git-filter-repo in `directory` -> directory."""
    if os.name == "nt":
        skip("the git-filter-repo stub is a POSIX shell script")
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, "git-filter-repo"), "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n" + script)
    os.chmod(f.name, 0o700)
    return directory


def sign(d):
    """Replace HEAD with the same commit carrying a gpgsig header."""
    raw = subprocess.check_output(["git", "-C", d, "cat-file", "commit", "HEAD"], timeout=60)
    header, _, body = raw.partition(b"\n\n")
    signed = header + b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n fake-signature\n -----END PGP SIGNATURE-----\n\n" + body
    commit = subprocess.check_output(["git", "-C", d, "hash-object", "-t", "commit", "-w", "--stdin"], input=signed, timeout=60).decode().strip()
    git(d, "update-ref", "refs/heads/main", commit)
    return commit


def idents(d):
    """-> (author_name, author_email, committer_name, committer_email) of HEAD."""
    return tuple(git(d, "log", "-1", "--format=%an%x00%ae%x00%cn%x00%ce").stdout.strip().split("\x00"))


def stale_hashes(d):
    """Full hashes HEAD's messages name that are not its ancestors: a rewrite left them untranslated."""
    named = {word.strip("().") for word in git(d, "log", "--format=%B").stdout.split()}
    return [h for h in named if len(h) == 40 and git(d, "merge-base", "--is-ancestor", h, "HEAD", check=False).returncode]


def settings(d):
    """Remote and branch settings by key, each key's values in order."""
    return sorted(git(d, "config", "--get-regexp", r"^(remote|branch)\.").stdout.strip().splitlines(), key=lambda x: x.split()[0])


def lock_refusals():
    """Two threads take reauthor's run lock at once, each held at its create until both are there -> how many were refused: one if the create is atomic."""
    run_lock, real, meet, out = load(os.path.join(SCRIPTS, "_lock.py")).run_lock, os.open, threading.Barrier(2, timeout=10), io.StringIO()

    def enter(_):
        try:
            with run_lock():
                meet.wait()  # held until the other has been refused
        except SystemExit:
            meet.wait()
    with tempfile.TemporaryDirectory() as d, contextlib.chdir(d), contextlib.redirect_stdout(out):
        repo(d, ["x"], ("A", "a@example.invalid"))  # the lock's create is the only os.open in a thread
        with mock.patch.object(os, "open", side_effect=lambda *a: (meet.wait(), real(*a))[1]), futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(enter, range(2)))
    return out.getvalue().count("another reauthor run")


def bare_env(*first):
    """The environment with PATH = the `first` directories, then those of git
    and the shell tools a reauthor run launches: git-filter-repo is on it only
    when `first` holds it."""
    tools = ("git",) if os.name == "nt" else ("git", "cp", "rm", "grep", "mv")  # Git for Windows' own sh supplies the rest
    dirs = list(dict.fromkeys(os.path.dirname(shutil.which(t) or skip(f"{t} is not on PATH")) for t in tools))
    if shutil.which("git-filter-repo", path=os.pathsep.join(dirs)):
        why = f"git-filter-repo sits beside {', '.join(tools)} on this machine, so no PATH of theirs lacks it"
        assert os.environ.get("GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO") != "1", why
        skip(why)
    return {**os.environ, "PATH": os.pathsep.join([*first, *dirs])}


@contextlib.contextmanager
def planted_links():
    """The temp directory of one in-process run, holding links at the names an earlier run of this
    process would have used: the run leaves their target, them and nothing else as it found them."""
    names = "rename.json map.json callback.py author.json committer.json rebase_todo".split()
    links = [] if os.name == "nt" else [f"coauthor_{os.getpid()}_{n}" for n in names]  # a Windows link needs privileges
    real, old_dir = shutil.rmtree, f"coauthor_{os.getpid()}"  # old_dir: a predictable run directory, left by an earlier run

    def rmtree(path, *args, **kwargs):  # the run directory, seen just before it goes
        assert os.name == "nt" or os.stat(path).st_mode & 0o77 == 0, "the run directory is not private"
        assert not git(".", "stash", "list").stdout, "the run directory went before the auto-stash was popped"
        real(path, *args, **kwargs)
    with tempfile.TemporaryDirectory() as private, mock.patch.object(tempfile, "tempdir", private), mock.patch.object(shutil, "rmtree", rmtree):
        victim = Path(private, "victim")
        victim.write_text("keep", encoding="utf-8")
        os.mkdir(Path(private, old_dir), 0o700)  # as private as a run's own, so only its being reused or removed shows
        for link in links:
            os.symlink(victim, Path(private, link))
        yield
        assert victim.read_text(encoding="utf-8") == "keep", "a run wrote through a planted link"
        assert sorted(os.listdir(private)) == sorted(["victim", old_dir, *links]), "a run left files in its temp directory, or removed one it did not create"


def call_main(main, argv):
    """Run a tool's main() as `argv` -> (exit status, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", argv), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main() or 0
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def _assertion_site(exc):
    """`file:line: source` of the assert that failed, for bare asserts."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{os.path.basename(last.filename)}:{last.lineno}: {last.line}"


def runner(tests, tmp_prefix="coauthorshiptests_"):
    """Shared main(): run every callable, print PASS/FAIL, return exit code.

    Each test takes one argument: an isolated temp dir, handed over fully
    resolved -- macOS resolves /var to /private/var, and a suite comparing a
    path it was given against a path the code produced would otherwise see two
    spellings of the same directory and call them different.
    """
    failed = []
    skipped = []
    with tempfile.TemporaryDirectory(prefix=tmp_prefix) as tmp:
        tmp = os.path.realpath(tmp)
        for t in tests:
            d = os.path.join(tmp, t.__name__)
            os.makedirs(d, exist_ok=True)
            try:
                t(d)
                print(f"  PASS  {t.__name__}")
            except Skipped as e:
                skipped.append(t.__name__)
                print(f"  SKIP  {t.__name__}: {e}")
            except AssertionError as e:
                failed.append(t.__name__)
                # A bare `assert x == y` carries no message, which on a
                # platform you cannot run locally leaves nothing to go on.
                detail = str(e) or _assertion_site(e)
                print(f"  FAIL  {t.__name__}: {detail}")
            except Exception as e:  # noqa: BLE001
                failed.append(t.__name__)
                print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
    passed = len(tests) - len(failed) - len(skipped)
    summary = f"\n{passed}/{len(tests)} passed"
    if skipped:
        summary += f", {len(skipped)} skipped"
    print(summary)
    return 1 if failed else 0


def collect(namespace):
    return [v for k, v in sorted(namespace.items())
            if k.startswith("test_") and callable(v)]
