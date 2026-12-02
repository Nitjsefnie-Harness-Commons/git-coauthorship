"""Suite for reauthor.py. `--reauthor` and `--recommitter` are separate
passes: a web-merged PR is authored by a person and committed by `GitHub
<noreply@github.com>`, so each matches and writes only its own field. Without
git-filter-repo the end-to-end tests skip, or fail when GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO=1.
"""
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import _util

_RA = _util.load(os.path.join(_util.SCRIPTS, "reauthor.py"))
_AS = _util.load(os.path.join(_util.SCRIPTS, "author_stats.py"))
OLD, NEW, HUMAN = ("Peter Z", "p@example.com"), ("Nitjsefnie", "z@example.com"), ("Human", "human@example.com")


def _require_filter_repo():
    _util.require_git()
    if not shutil.which("git-filter-repo"):
        assert os.environ.get("GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO") != "1", "git-filter-repo is required here and not on PATH"
        _util.skip("git-filter-repo is not available on PATH")


def _out(d, *args, env=None):
    return _util.git(d, *args, env=env).stdout.strip()


def _tracked(tmp):
    """-> (repository whose `main` tracks `origin`, the bare remote)."""
    d, remote = os.path.join(tmp, "r"), os.path.join(tmp, "remote.git")
    _util.repo(d, ["subject"], OLD, HUMAN)
    _out(tmp, "init", "--bare", "-q", remote)
    _out(d, "remote", "add", "origin", remote)
    _out(d, "push", "-q", "-u", "origin", "main")
    return d, remote


def _reauthor(d, *args, env=None, code=0, log=None):
    """reauthor.py run in `d`; with `log`, its output goes through that file as a shell's `> log 2>&1` sends it, and r.stdout is what the file holds."""
    held = (lock := Path(_out(d, "rev-parse", "--path-format=absolute", "--git-common-dir"), "reauthor.lock")).exists()
    with tempfile.TemporaryDirectory(prefix="own tmp ") as private, open(log or os.devnull, "w", encoding="utf-8") as sink:  # the run's own TMPDIR, with a space: it leaves nothing there, however it ends
        r = subprocess.run([sys.executable, os.path.join(_util.SCRIPTS, "reauthor.py"), *args], cwd=d, env={**(env or os.environ), "TMPDIR": private}, start_new_session=code < 0, text=True, check=False, timeout=300,
                           **({"stdout": sink, "stderr": subprocess.STDOUT} if log else {"capture_output": True}))
        r.stdout = Path(log).read_text(encoding="utf-8") if log else r.stdout
        assert r.returncode == code, f"reauthor.py exited {r.returncode}: {r.stdout}\n{r.stderr}"
        assert not os.listdir(private) and lock.exists() == held, "a run left files in its TMPDIR or its lock, or removed the lock it found"
    return r


def test_a_filter_repo_missing_or_beside_git_fails_only_when_ci_requires_it(_tmp):
    """_require_filter_repo (absent) and bare_env (found beside git) skip unless the variable is 1; None removes it."""
    for value, want in ((None, _util.Skipped), ("", _util.Skipped), ("0", _util.Skipped), ("1", AssertionError)):
        for check, which in ((_require_filter_repo, {"side_effect": ["git", None]}), (_util.bare_env, {"return_value": "/x/git"})):
            with mock.patch.dict(os.environ, {} if value is None else {"GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO": value}, clear=True), mock.patch.object(shutil, "which", **which):
                try:
                    check()
                except (_util.Skipped, AssertionError) as e:
                    assert isinstance(e, want), (check.__name__, value, e)
                    continue
                raise AssertionError((check.__name__, value))


def test_rewrite_identity_rejects_an_unknown_field(_tmp):
    """The field name is interpolated straight into generated callback source,
    so an unvetted value would be an injection point, not just a typo."""
    try:
        _RA.rewrite_identity(None, "commiter", "A", "a@x", "B", "b@x")
    except ValueError as e:
        assert "author" in str(e) and "committer" in str(e), e
        return
    raise AssertionError("rewrite_identity accepted a bogus field name")


def test_zero_match_identity_rewrite_preserves_signed_history(tmp):
    _util.repo(d := os.path.join(tmp, "r"), ["subject"], OLD, HUMAN)
    head = _util.sign(d)

    out = _reauthor(d, "--reauthor", "Nobody", "nobody@example.invalid", *NEW, env=_util.bare_env()).stdout

    assert _out(d, "rev-parse", "HEAD") == head, "a zero-match rewrite changed signed history"
    assert "[filter-repo] --reauthor: 0 matching commits; history left untouched." in out.splitlines(), out


def test_stop_at_preserves_a_signed_boundary_object(tmp):
    """The pass prints its count and signature risk; the boundary keeps its bytes."""
    _require_filter_repo()
    _util.repo(d := os.path.join(tmp, "r"), ["subject"], OLD, HUMAN)
    boundary = _util.sign(d)
    boundary_bytes = _out(d, "cat-file", "commit", boundary)
    _util.commit(d, "child", OLD, HUMAN)

    out = _reauthor(d, "--reauthor", *OLD, *NEW, "--stop-at", boundary).stdout.splitlines()

    for line in ("[filter-repo] --reauthor: 1 matching commit will be rewritten.",
                 "[warn] GPG signatures in the processed history will be stripped; "
                 "signed commits and their descendants will receive new SHAs."):
        assert line in out, out
    after = _out(d, "cat-file", "commit", boundary)
    assert after == boundary_bytes and "gpgsig " in after
    assert _out(d, "rev-parse", "HEAD^") == boundary and _util.idents(d)[:2] == NEW


def test_identity_rewrite_restores_current_branch_upstream(tmp):
    _require_filter_repo()
    d, _remote = _tracked(tmp)
    push_remote = os.path.join(tmp, "push.git")
    _out(tmp, "init", "--bare", "-q", push_remote)
    _out(d, "remote", "set-url", "--push", "origin", push_remote)
    _out(d, "config", "--add", "remote.origin.fetch", "+refs/pull/*:refs/remotes/origin/pull/*")
    before = _util.settings(d)

    _reauthor(d, "--reauthor", *OLD, *NEW)

    assert _util.settings(d) == before
    _out(d, "push", "--force")
    assert _out(push_remote, "rev-parse", "refs/heads/main") == _out(d, "rev-parse", "HEAD")


def test_push_overwrites_only_the_remote_tip_this_clone_last_saw(tmp):
    """The lease is what refs/remotes/origin/<branch> held before the rewrite
    (an --all-refs pass strips it): a remote moved since, or a branch the clone
    never fetched, is left as it was; a separate push URL is pushed unchecked."""
    recent, new, ok = ["--recent", "1", *NEW], ["checkout", "-q", "-b", "new"], "[push] Force-pushed."
    moved = "[push] ERROR: the remote branch moved since this clone last saw it; the rewritten local history was not pushed."
    behind = [["push", "-q", "origin", "HEAD:main"], ["update-ref", "refs/remotes/origin/main", "HEAD~1"]]
    rows = [(recent, [], 0, ok, "remote.git", "main"), (recent, behind, 1, moved, "remote.git", "main"),
            (recent, [["remote", "set-url", *u, "origin", "../remote.git"] for u in ([], ["--push"])] + behind,
             1, moved, "remote.git", "main"),
            (recent, [new], 0, ok, "remote.git", "new"),
            (recent, [new, ["push", "-q", "origin", "HEAD~1:refs/heads/new"], ["update-ref", "-d", "refs/remotes/origin/new"]],
             1, moved, "remote.git", "new"),
            (recent, [["init", "--bare", "-q", "../push.git"], ["remote", "set-url", "--push", "origin", "../push.git"]], 0,
             "[push] Force-pushed to the separate push URL; the push was not checked against the remote.", "push.git", "main"),
            (recent, [["remote", "set-url", "origin", "../missing.git"]], 1,
             "[push] ERROR: git push failed; the rewritten local history was not pushed.", "remote.git", "main")]
    rows += [(["--all", *NEW, "--all-refs"], [], 0, ok, "remote.git", "main")] * bool(shutil.which("git-filter-repo"))
    for i, (args, prep, code, line, remote, branch) in enumerate(rows):
        d, _remote = _tracked(os.path.join(tmp, str(i)))
        _util.commit(d, "two", OLD)
        for step in prep:
            _out(d, *step)
        where = os.path.join(d, os.pardir, remote)
        before = _tip(where, f"refs/heads/{branch}")
        out = _reauthor(d, *args, "--push", code=code).stdout
        assert line in out.splitlines() and f"By: {NEW[0]}" in _out(d, "log", "-1", "--format=%B"), (prep, out)
        assert _tip(where, f"refs/heads/{branch}") == (_tip(d, "HEAD") if code == 0 else before), (prep, out)


def test_restore_does_not_copy_global_remote_values_into_local_config(tmp):
    _require_filter_repo()
    d, remote = _tracked(tmp)
    global_config = os.path.join(tmp, "global.gitconfig")
    _out(tmp, "config", "--file", global_config, "remote.origin.url", os.path.join(tmp, "global.git"))
    env = {**os.environ, "GIT_CONFIG_GLOBAL": global_config, "GIT_CONFIG_NOSYSTEM": "1"}

    _reauthor(d, "--reauthor", *OLD, *NEW, env=env)

    assert _out(d, "config", "--local", "--get-all", "remote.origin.url", env=env).splitlines() == [remote]


def test_failed_filter_repo_still_restores_remote_and_upstream(tmp):
    _util.require_git()
    fake = _util.stub(os.path.join(tmp, "bin"), 'if [ "$1" = "--help" ]; then exit 0; fi\n'
                      "git config --remove-section remote.origin >/dev/null 2>&1 || true\n"
                      "git config --remove-section branch.main >/dev/null 2>&1 || true\n"
                      "exit 9\n")
    d, remote = _tracked(tmp)
    env = {**os.environ, "PATH": fake + os.pathsep + os.environ["PATH"]}

    result = _reauthor(d, "--reauthor", *OLD, *NEW, env=env, code=1)

    assert "git-filter-repo failed" in result.stdout
    assert _out(d, "remote", "get-url", "origin") == remote
    assert _out(d, "config", "--get", "branch.main.remote") == "origin"


def test_restore_configuration_failure_is_not_silenced(_tmp):
    def refuse_unset(args, **_kwargs):
        """No git runs, so nothing reaches a real repository."""
        return subprocess.CompletedProcess(args, 0 if "--add" in args else 9, b"", b"denied")
    tracking = {"branch": "main", "remote": ["origin"], "merge": [], "pushRemote": []}
    with mock.patch.multiple(_RA, _ORIGIN_CONFIG={}, _BRANCH_TRACKING=tracking), \
            mock.patch.object(_RA.subprocess, "run", refuse_unset):
        try:
            _RA.__dict__["_restore_origin"]()
        except subprocess.CalledProcessError:
            return
    raise AssertionError("configuration restoration failure was ignored")


def test_each_identity_pass_matches_and_writes_only_its_own_field(tmp):
    """Each pass matches on its own field; both in one run need per-field
    sidecars, as they share the run directory."""
    _require_filter_repo()
    bot, github = ("Bot", "bot@example.com"), ("GitHub", "noreply@github.com")
    for i, (committer, args, want) in enumerate((
            (bot, ["--recommitter", *OLD, *NEW], (*OLD, *bot)),
            (bot, ["--recommitter", *bot, *NEW], (*OLD, *NEW)),
            (github, ["--reauthor", *OLD, *NEW, "--recommitter", *github, *NEW], (*NEW, *NEW)))):
        _util.repo(d := os.path.join(tmp, str(i)), ["subject"], OLD, committer)
        _reauthor(d, *args)
        assert _util.idents(d) == want, (args, _util.idents(d))


def test_older_inherit_pattern_is_configurable(_tmp):
    """The historical Opus boundary heuristic is policy, not a universal git
    fact. Callers must be able to choose which existing trailer propagates."""
    kimi, default = "Co-Authored-By: Kimi K3 <noreply@kimi.com>", "Co-Authored-By: Default Agent <agent@example.com>"
    trailers = {"old-anchor": "Co-Authored-By: Human <h@example.com>", "gap": None, "new-anchor": kimi}
    with mock.patch.object(_RA, "get_all_trailers", lambda: trailers):
        for pattern, want in (("Kimi", kimi), (r"(?!)", default)):
            assert _RA.build_mapping(list(trailers), 0, None, default, inherit_pattern=pattern)["gap"] == want, pattern


def test_parse_when_accepts_epoch_and_iso8601_forms(_tmp):
    assert [_RA.parse_when(s) for s in ("1704067200.9", "2024-01-01T00:00:00Z", "2024-01-01T00:00:00")] == [1704067200] * 3


TRAILER = "Co-Authored-By: Opus 5 <noreply@anthropic.com>"
# mode -> (argv, text its rewrite leaves in `git log --format=_LOG`, the
# count line it prints, that count when scoped, widened and --stop-at bound).
_LOG = "%B%an <%ae>|%cn <%ce>"
_MODES = {
    "--reauthor": (["--reauthor", *OLD, *NEW], f"{NEW[0]} <{NEW[1]}>|{OLD[0]}",
                   "--reauthor: {} matching", (4, 7, 3)),
    "--recommitter": (["--recommitter", *OLD, *NEW], f"{OLD[1]}>|{NEW[0]}",
                      "--recommitter: {} matching", (4, 7, 3)),
    "--older": (["--older", *NEW], f"By: {NEW[0]}", "Filling {} commits", (2, 2, 1)),
    "--all": (["--all", *NEW], f"By: {NEW[0]}", "", ()),
    "--rename": (["--rename", "Opus 5", "noreply@anthropic.com", "Claude Opus 5",
                  "noreply@anthropic.com"], "By: Claude Opus 5",
                 "[rename] {} commit(s) carry", (2, 4, 2)),
}
_REFS = ("feature", "main", "other", "refs/remotes/origin/main")


def _git(d, *args):
    return _util.git(d, *args, check=False)


def _tip(d, ref):
    return _git(d, "rev-parse", "-q", "--verify", ref).stdout.strip()


def _fixture(d):
    """`feature` checked out, `main` and `origin/main` at the base commit,
    `other` in a second worktree; `feature` and `other` each add a TRAILER
    commit, its `cherry-pick -x` copy, then its revert (a gap). All OLD's."""
    repo, worktree = os.path.join(d, "repo"), os.path.join(d, "wt")
    _util.repo(repo, ["subject"], OLD)
    for args in (["worktree", "add", "-q", "-b", "other", worktree], ["checkout", "-q", "-b", "feature"],
                 ["update-ref", "refs/remotes/origin/main", "main"], *[["tag", "-a", t, "-m", f"release\n\nquotes {TRAILER} here\n\n{TRAILER}", *on] for t, on in (("y", []), ("v1", ["y"]), ("x", []))], ["update-ref", "refs/custom/x", "refs/tags/x"], ["tag", "-d", "x", "y"]):  # x: a tag only refs/custom/x reaches; y: one only v1 reaches
        _util.git(repo, *args)
    for where, branch in ((repo, "feature"), (worktree, "other")):
        work = _util.commit(where, f"{branch} work\n\n{TRAILER}\n\n{TRAILER}", OLD)  # the first is body text
        _util.commit(where, f"{branch} pick\n\n{TRAILER}\n(cherry picked from commit {work})", OLD)
        _util.commit(where, f"{branch} gap\n\nThis reverts commit {work}.", OLD)
    return repo


def _main_in(d, *args):
    """main() in `d`, under exported GIT_* variables, -> (exit status, stdout,
    [(stdout length, argv)] per filter-repo pass); without git-filter-repo passes are only recorded."""
    found, runs, real = shutil.which("git-filter-repo"), [], _RA.__dict__["_run_filter_repo"]
    path = os.environ["PATH"] if found else _util.stub(os.path.join(d, os.pardir, "bin"), "exit 0\n") + os.pathsep + os.environ["PATH"]

    def recording(command):
        runs.append((sys.stdout.tell(), command))
        assert (lock := Path(d, ".git", "reauthor.lock")).read_text(encoding="utf-8") == str(os.getpid()) and (os.name == "nt" or lock.stat().st_mode & 0o777 == 0o600), "a pass ran without this run's owner-only lock"
        return real(command) if found else None
    with mock.patch.multiple(_RA, _run_filter_repo=recording), mock.patch.dict(os.environ, PATH=path, GIT_DIR=os.path.join(d, ".git"), GIT_OBJECT_DIRECTORY=os.path.join(d, ".git", "objects"), GIT_TEMPLATE_DIR=os.path.join(d, ".git", "worktrees", "wt"), GIT_CONFIG_PARAMETERS="'safe.bareRepository'='explicit'", GIT_DEFAULT_HASH="sha256"), \
            contextlib.chdir(d), _util.planted_links():
        code, out, _err = _util.call_main(_RA.main, ["reauthor", *args])
    return code, out, runs


def test_each_mode_rewrites_only_the_scope_it_prints(tmp):
    """Each mode alone, with --all-refs, and with --stop-at beside it (the
    bound wins), plus --all-refs beside --recent; with git-filter-repo also
    the refs moved, reflogs and old objects kept, and what was written."""
    cases = [(mode, extra) for mode in _MODES for extra in
             ([], ["--all-refs"], ["--all-refs", "--stop-at", "main"])]
    problems = []
    for i, (mode, extra) in enumerate(cases + [("--all", ["--all-refs", "--recent", "1", *NEW])]):
        d = _fixture(os.path.join(tmp, str(i)))
        before = {ref: _tip(d, ref) for ref in _REFS}
        reflogs = [_git(d, "reflog", "--format=%H", ref).stdout for ref in ("main", "other")]
        code, out, runs = _main_in(d, *extra, *_MODES[mode][0])
        kind, tag, stop = 2 if "--stop-at" in extra else int("--all-refs" in extra), f"[{mode[2:]}]", before["main"]
        here = f"{tag} scope: the current branch — refs/heads/feature"
        scope, note, bound = [
            (here, f"{tag} Other refs are untouched. Pass --all-refs to rewrite the whole repository.", "HEAD"),
            (f"{tag} scope: every ref in the repository — refs/custom/x, refs/heads/feature, refs/heads/main, "
             "refs/heads/other, refs/remotes/origin/main, refs/tags/v1", None, None),
            (f"{here}, bounded to {stop[:7]}..HEAD (--all-refs has no effect with --stop-at)",
             f"{tag} Other refs are untouched.", f"{stop}..HEAD")][kind]
        line = next((x for x in out.splitlines() if x.startswith(f"{tag} scope: ")), "")
        argv, (wrote, counted, counts) = runs[0][1] if runs else [], _MODES[mode][1:]
        checks = {
            "exit status": code == 0, "scope line": line == scope,
            "note": note in out.splitlines() if note else "Other refs are untouched" not in out,
            "scope before the pass": bool(runs) and 0 <= out.find(line) < runs[0][0],
            "--refs": (argv[argv.index("--refs") + 1] if "--refs" in argv else None) == bound,
            "count": not counts or counted.format(counts[kind]) in out}
        if shutil.which("git-filter-repo"):
            moved = {ref for ref in _REFS if _tip(d, ref) != before[ref]}
            other = _git(d, "log", "-1", "--format=%B", "other").stdout
            checks.update({
                "refs moved": {"feature", "other"} <= moved if kind == 1 else moved == {"feature"},
                "reflogs": kind == 1 or all(reflogs) and reflogs == [
                    _git(d, "reflog", "--format=%H", ref).stdout for ref in ("main", "other")],
                "old objects": kind == 1 or all(
                    _git(d, "cat-file", "-e", before[ref]).returncode == 0 for ref in ("feature", "main")),
                "rewrite": kind == 2 or wrote in _git(d, "log", f"--format={_LOG}").stdout,
                "body text": f"work\n\n{TRAILER}\n\n" in _git(d, "log", "--format=%B").stdout, "hashes named": not _util.stale_hashes(d),
                "tag messages": _git(d, "for-each-ref", "--format=%(contents)", "refs/tags").stdout + _git(d, "cat-file", "tag", *_git(d, "cat-file", "tag", "refs/tags/v1").stdout.split()[1:2]).stdout.partition("\n\n")[2] + "\n" == f"release\n\nquotes {TRAILER} here\n\n{TRAILER.replace('Opus', 'Claude Opus') if (mode, kind) == ('--rename', 1) else TRAILER}\n\n" * (2 + (kind == 1)),  # x's copy lands under refs/tags/refs/custom/x; then y's message
                "other's own commit": kind != 1 or mode not in ("--all", "--older")
                or ("By: " in other) == (mode == "--all")})
        failed = [name for name, ok in checks.items() if not ok]
        if failed:
            problems.append(f"{mode} {extra}: {failed}\n{out}")
    assert not problems, "\n".join(problems)


def test_filter_repo_is_needed_only_by_a_pass_that_runs_it(tmp):
    d, paths = _fixture(os.path.join(tmp, "r")), (tmp,) if os.name == "nt" else (tmp, _util.stub(os.path.join(tmp, "broken"), "exit 1\n"))  # the broken one is a POSIX stub
    head, _ = _tip(d, "HEAD"), Path(d, "f.txt").write_text("edit\n")  # popped after any restore
    for path, mode, recent in ((p, m, r) for p in paths for m in _MODES for r in ([], ["--recent", "1", *OLD])):
        out = _reauthor(d, *recent, *_MODES[mode][0], code=1, env=_util.bare_env(path)).stdout
        assert _tip(d, "HEAD") == head and Path(d, "f.txt").read_text() == "edit\n" and f"ERROR: git-filter-repo is required for {'--older / --all' if mode in ('--older', '--all') else mode} but is not installed." in out.splitlines(), (path, mode, recent, out)
    assert _reauthor(d, "--recent", "1", *OLD, "--reauthor", "Nobody", "n@example.invalid", *NEW, env=_util.bare_env()).stdout.endswith("Done.\n") and _trailers(d, "-1") == [f"Co-Authored-By: {OLD[0]} <{OLD[1]}>\n"]  # matches nothing
    if (tip := _tip(d, "HEAD")) and shutil.which("git-filter-repo") and os.name != "nt":  # an --all-refs pass rewrote every ref, then the next one fails
        assert "Traceback" not in (r := _reauthor(d, "--recent", "1", *OLD, "--all-refs", *_MODES["--reauthor"][0], *_MODES["--recommitter"][0], code=1, env=_util.bare_env(_util.stub(os.path.join(tmp, "once"), f'[ "$1" = --help ] || [ ! -e "$0.ran" ] || exit 3\n[ "$1" = --help ] || : > "$0.ran"\nexec "{shutil.which("git-filter-repo")}" "$@"\n')))).stdout + r.stderr and f"ERROR: the branch could not be put back at {tip[:7]}: an earlier --all-refs pass already rewrote every ref and pruned it" in r.stdout.splitlines() and Path(d, "f.txt").read_text() == "edit\n" and not _git(d, "stash", "list").stdout, r.stdout


def test_runs_that_rewrite_nothing(tmp):
    """Refusals, and passes that stop after their preflight (so strip no
    signature); outside a repository rename_scope reports nothing."""
    d, remote = _fixture(tmp), os.path.join(tmp, "remote.git")
    head, other, rename, none = _tip(d, "HEAD"), _tip(d, "other"), _MODES["--rename"][0], "[rename] Nothing to rename — not running filter-repo."
    for args in (["init", "--bare", "-q", remote], ["remote", "add", "origin", remote], ["push", "-q", "origin", "main:feature"], ["update-ref", "-d", "refs/remotes/origin/feature"]):
        _util.git(d, *args)  # the remote holds a `feature` this clone never fetched
    Path(d, "f.txt").write_text("edit\n")  # stashed, then popped
    for args, code, line in (
            (["--all-refs", "--recent", "1", *NEW], 1, "ERROR: --all-refs widens --older, --all, --rename, "
             "--reauthor and --recommitter; none of them was given."),
            *[(["--dry-run", *mode], 1, "ERROR: --dry-run currently scopes --rename only.") for mode in (_MODES["--reauthor"][0], [*rename, "--recent", "1", *NEW])],  # --rename alone: --recent would rewrite first
            (["--dry-run", *rename], 0, "[rename] --dry-run: stopping before any rewrite."),
            (["--dry-run", "--push", *rename], 0, "[push] --dry-run: push skipped."),
            (["--rename", "Nobody", "n@example.com", *NEW], 0, none), (["--recent", "0", *NEW, "--stop-at", "HEAD"], 0, "[stop-at] Nothing to rebase — HEAD is at or before stop boundary."),
            (["--stop-at", "HEAD~1", *rename], 0, none), (["--recent", "-1", *NEW, "--stop-at", "HEAD~1"], 1, "ERROR: --recent -1: N must be at least 1.")):
        status, out, runs = _main_in(d, *args)
        assert (status, runs, _tip(d, "HEAD"), _tip(remote, "feature")) == (code, [], head, _tip(d, "main")) \
            and line in out.splitlines(), (args, out)
    assert (r := _reauthor(d, *_MODES["--reauthor"][0], code=1, log=Path(d, "f.txt"))).stdout.startswith("ERROR: this run's output goes to 'f.txt'") and _tip(d, "HEAD") == head, r.stdout  # a tracked log: every mode's auto-stash would take it
    for plant, pid in ((Path.write_text, "4242"), (lambda lock, _: lock.write_text("", encoding="utf-8"), "unknown"),  # a run still going (or killed before its cleanup), one killed before it wrote its PID,
                       *[(lambda lock, _: (lock.unlink(), lock.symlink_to("gone")), "unknown")] * (os.name != "nt")):  # and one that released it between this run's create and its read (a Windows link needs privileges)
        plant(lock := Path(d, ".git", "reauthor.lock"), pid)
        r = _reauthor(wt := os.path.join(tmp, "wt"), *_MODES["--reauthor"][0], "--stop-at", "missing", code=1)  # another worktree; refused before --stop-at is read
        assert _tip(wt, "HEAD") == other and not r.stderr and r.stdout.splitlines() == [f"ERROR: another reauthor run (PID {pid}) holds {lock}; no history was changed.", f"Wait for it to finish. If that process is gone, delete {lock} and run again."], (r.stdout, r.stderr)
    with mock.patch.dict(_RA.run_lock.__wrapped__.__globals__, os=mock.Mock(O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL, O_WRONLY=os.O_WRONLY, open=mock.Mock(side_effect=PermissionError(13, "Permission denied")))):  # a lock no run may create, as Windows says of a directory there
        status, out, runs = _main_in(d, *_MODES["--reauthor"][0])
    assert (status, runs, out.splitlines()) == (1, [], [f"ERROR: cannot create {lock}: Permission denied; no history was changed."]), out
    assert _util.lock_refusals() == 1, "two runs taking the lock at once were not told apart: one in, one refused"
    with contextlib.chdir(tmp):
        assert _RA.rename_scope("A", "a@x", X, False) == (None, [], {})


X, SOB = f"Co-Authored-By: {NEW[0]} <{NEW[1]}>", "Signed-off-by: Dev <dev@example.invalid>"
_N6 = "".join(f"n{i}\n" for i in range(6))
# message, then what --recent/--older and what --all leave of it: a new
# paragraph, joined to git's trailer block, unchanged (None) or this text.
_SHAPES = [
    ("two\nCo-Authored-By: Model Y <y@example.invalid>\n", "para", "para"),
    ("two\n\nCo-authored-by: Model Y <y@example.invalid>\n", None, f"two\n\n{X}\n"),
    ("two mentions Co-Authored-By support\n", "para", "para"),
    (f"two\n\n{SOB}\n", "join", "join"),
    ("two\n\nSee the Co-Authored-By: docs here\n\n\nmore  \n", "para", "para"),
    (f"two\n\nCo-authored-by: Old\n <o@example.invalid>\nnot a trailer\n{SOB}\nCO-AUTHORED-BY : Old2 <p@x.invalid>\n",
     None, f"two\n\nnot a trailer\n{SOB}\n{X}\n"),
    (f"two\n\n{SOB}\n\n{SOB}\n# a comment\n", *[f"two\n\n{SOB}\n\n{SOB}\n{X}\n# a comment\n"] * 2),
    ("two\n\nCo-authored-by: Old\n\t<o@x.invalid>\nReviewed-by: R\n <r@x.invalid>\n", None,
     f"two\n\nReviewed-by: R\n <r@x.invalid>\n{X}\n"),
    # git keeps a block holding other lines only while its trailer lines * 3 >= those lines.
    (f"two\n\n{SOB}\nCo-authored-by: A <a@x.invalid>\n" + _N6, None, f"two\n\n{SOB}\n{_N6}{X}\n"),
    (f"two\n\n{SOB}\n <d@x.invalid>\nReviewed-by : R <r@example.invalid>\n" + "".join(f"Co-authored-by: {c} <c@x.invalid>\n" for c in "ABC") + _N6 + "n6\n",
     None, f"two\n\n{SOB}\n <d@x.invalid>\nReviewed-by : R <r@example.invalid>\n{_N6}n6\n{X}\n")]


def _trailers(d, *args):
    return _git(d, "log", "-z", "--format=%(trailers:only,unfold)", *args).stdout.split("\0")[:-1]


def test_trailers_are_judged_and_written_as_git_parses_them(tmp):
    """Each shape in each mode: author-stats' verdict decides a fill and is
    co-authored after it, every trailer git parsed is still parsed (--all
    keeps one co-author, X) and no other text moves. --recent needs only git."""
    modes = [(["--recent", "1", *NEW], 1)] + [(["--older", *NEW], 1), (["--all", *NEW], 2), (
        ["--all", *NEW, "--stop-at", "HEAD~1"], 2)] * bool(shutil.which("git-filter-repo"))
    problems = []
    for i, (shape, (args, column)) in enumerate((s, m) for s in _SHAPES for m in modes):
        _util.repo(d := os.path.join(tmp, str(i)), ["zero", "one", "two"], OLD)
        _out(d, "commit", "-q", "--amend", "--cleanup=verbatim", "-m", shape[0])
        before, missing = _trailers(d, "-1")[0].splitlines(), _util.call_main(_AS.main, ["s", "-C", d, "HEAD~1.."])[0]
        _reauthor(d, *args)
        want = {"para": shape[0] + f"\n{X}\n", "join": shape[0] + f"{X}\n", None: shape[0]}.get(shape[column], shape[column])
        kept = [t for t in before if column == 1 or not t.lower().startswith("co-authored-by:")]
        got = (_git(d, "log", "-1", "-z", "--format=%B").stdout[:-1], _trailers(d, "-1")[0].splitlines(),
               _util.call_main(_AS.main, ["s", "-C", d, "HEAD~1.."])[0])
        if got != (want, kept + [X] * (want != shape[0]), 0) or column == 1 and missing != (want != shape[0]):
            problems.append(f"{args} {shape[0]!r}: missing before {missing}, got {got}")
    assert not problems, "\n".join(problems)
    _ = _util.repo(d := os.path.join(tmp, "sep"), ["zero"], OLD), _out(d, "config", "trailer.separators", "#"), _out(d, "commit", "-q", "--amend", "-m", f"zero\n\n{(rev := 'Reviewed-by: R <r@example.invalid>')}")  # parsed with git's default separator, unlike Signed-off-by's built-in prefix
    assert [_reauthor(d, "--recent", "1", *NEW).returncode for _ in "12"] == [0, 0] and _git(d, "log", "-1", "--format=%B").stdout == f"zero\n\n{rev}\n{X}\n\n" and _util.call_main(_AS.main, ["s", "-C", d])[0] == 0


def _state(d):
    """Branch tip, HEAD, stash list, work tree, and any rebase left stopped."""
    return [_git(d, *a).stdout for a in (["rev-parse", "main", "HEAD"], ["symbolic-ref", "HEAD"], ["stash", "list"], ["status", "--porcelain"])] + [p for p in ("rebase-merge", "rebase-apply") if Path(d, ".git", p).exists()]


def test_recent_tags_empty_commits_and_ends_loudly_when_one_stays_untagged(tmp):
    """An empty commit is amended like any other; a commit-msg hook that refuses or strips the trailer ends the run with no Done and everything as it was (the hook rows are POSIX shell: not run on Windows)."""
    rows = [("", "", 0), ("exit 1", "ERROR: rebase failed.", 1), ("kill -INT 0", "[rebase] The branch is back at", -2),  # Ctrl-C reaches the whole process group
            ('grep -v "^Co-Authored-By" "$1" >"$1.t"; mv "$1.t" "$1"', "left 2 commit(s) without a parsed co-author trailer", 1)]
    for i, (hook, error, status) in enumerate(rows[:1] if os.name == "nt" else rows):
        _util.repo(d := os.path.join(tmp, str(i)), ["zero"], OLD)
        for message in ("one", "two"):
            _out(d, "commit", "-q", "--allow-empty", "-m", message)
        if hook:
            _ = (msg_hook := Path(d, ".git", "hooks", "commit-msg")).write_text(f"#!/bin/sh\n{hook}\n"), msg_hook.chmod(0o700)
        Path(d, "wip.txt").write_text("wip\n")
        _out(d, "add", "wip.txt")  # staged: a reset after the stash pop would drop it
        before, r = _state(d), _reauthor(d, "--recent", "2", *NEW, code=status, env=_util.bare_env())
        assert ("Done." in r.stdout.splitlines()) == (not hook) and error in r.stdout and (_state(d) == before if hook else _trailers(d, "-2") == [f"{X}\n"] * 2), (hook, r.stdout)


def test_recent_refuses_before_touching_anything_and_reaches_the_root(tmp):
    """A merge among the last N first-parent commits, N past the root and a rebase already in progress are refused with everything as it was; N at the root tags every commit."""
    two = [["commit", "-q", "--allow-empty", "-m", "two"]]
    side = [["checkout", "-q", "-b", "side"], ["commit", "-q", "--allow-empty", "-m", "side"], ["checkout", "-q", "main"], *two, ["merge", "-q", "--no-edit", "side"]]
    lost = "ERROR: this run's output goes to '"  # paths are quoted; a fourth item: the untracked file the output is redirected into, in whose directory the run starts
    rows = [("2", side, "ERROR: --recent 2 reaches merge commit "), ("4", two, "ERROR: --recent 4 exceeds the 3 commits"),
            ("1", [*two, lambda d: Path(d, ".git", "rebase-merge").mkdir()], "ERROR: a rebase is already in progress"), ("3", two, "Done."), ("0", two, "ERROR: --recent 0: N must be at least 1."), ("-1", two, "ERROR: --recent -1: N"),
            ("1", [["mv", "f.txt", "g.txt"], ["commit", "-q", "-m", "moved"]], lost + "f.txt", "f.txt"),
            ("1", [["rm", "-q", "f.txt"], ["commit", "-q", "-m", "gone"]], lost + "f.txt/y", "f.txt/y"),
            ("1", [["read-tree", "--prefix=u/", "HEAD"], ["commit", "-q", "-m", "under"], ["rm", "-rq", "--cached", "u"], ["commit", "-q", "-m", "out"]], lost + "u", "u"),
            ("1", [["rm", "-q", "f.txt"], ["commit", "-q", "-m", "gone"], lambda d: Path(d, ".git", "info", "exclude").write_text("f.txt\n")], lost + "f.txt", "f.txt"),  # ignored
            ("1", [["update-ref", "refs/stash/x", "HEAD"]], "Cannot save the current status", "inside.log"),  # a stash git cannot make
            ("3", two, "Done.", "sub/out.log"), ("3", [["rm", "-q", "f.txt"], ["commit", "-q", "-m", "gone"]], "Done.", "f.tx[t]")]  # the last two stash their own change: an edit over the user's stash, an untracked f.txt the range deletes
    for i, (n, setup, said, *redirect) in enumerate(rows):
        _util.repo(d := os.path.join(tmp, str(i)), ["zero", "one"], OLD)
        for args in setup:
            _ = args(d) if callable(args) else _out(d, *args)
        done, edit = said == "Done.", i > 7
        log = Path(d, *redirect or ["inside.log"]) if redirect or done else None
        if log:  # exists before the run starts, as a shell makes it
            _ = log.parent.mkdir(exist_ok=True), log.write_text("")
        if done:  # the user's own stash, which a run with nothing tracked to stash must leave alone
            Path(d, "f.txt").write_text("mine\n")
            _out(d, "stash", "push", "-q")
        if edit:
            Path(d, "f.txt").write_text("edit\n")
        before, r = _state(d), _reauthor(log.parent if log else d, "--recent", n, *NEW, code=int(not done), log=log)
        assert said + _out(d, "rev-parse", "HEAD")[:7] * (setup is side) in r.stdout, (n, said, r.stdout)
        if done:
            assert _trailers(d) == [f"{X}\n"] * 3 and _git(d, "stash", "list").stdout == before[2] and "No local" not in r.stdout, r.stdout
            assert ("auto-stash" in r.stdout) == edit == (Path(d, "f.txt").read_text() == "edit\n"), r.stdout  # this run's own stash is made and popped only with a change of its own
        else:
            assert _state(d) == before and "Saved working directory" not in r.stdout, (n, said, r.stdout)  # not "auto-stash": a failed stash's error quotes it


def test_older_anchors_and_inherits_only_trailers_git_parses(tmp):
    """A glued line anchors nothing; a parsed GitHub-cased trailer anchors and
    is inherited; --between fills interior gaps only, not the oldest or newest."""
    _require_filter_repo()
    opus, human = "Co-authored-by: Opus 5 <o@example.invalid>", "Co-Authored-By: Human <h@example.invalid>"
    _util.repo(tmp, ["pre", f"zero\n\n{human}", f"one\n{opus}", f"two\n\n{opus[:-20]}\n {opus[-19:]}", "three", f"four\n\n{human}", "five"], OLD)
    _reauthor(tmp, "--older", *NEW, "--between")
    assert _trailers(tmp, "--reverse") == ["", f"{human}\n", f"{X}\n", f"{opus}\n", f"{opus}\n", f"{human}\n", ""]
    assert _git(tmp, "log", "-1", "--format=%B", "HEAD~4").stdout == f"one\n{opus}\n\n{X}\n\n"


def test_recent_with_older_tags_only_the_newest_n(tmp):
    """--older fills every commit outside the newest N with its own trailer; --between spares the oldest."""
    _require_filter_repo()
    recent, anchor = "Co-Authored-By: Recent R <r@example.invalid>\n", "Co-Authored-By: Anchor A <a@example.invalid>\n"
    for n, between in ((1, 0), (2, 0), (3, 0), (1, 1), (2, 1), (3, 1)):
        _util.repo(d := os.path.join(tmp, f"{n}{between}"), ["a", f"b\n\n{anchor}", "c", "d"], OLD)
        _reauthor(d, "--recent", str(n), "Recent R", "r@example.invalid", "--older", *NEW, *["--between"] * between)
        assert _trailers(d, "--reverse") == ["" if between else f"{X}\n", anchor, f"{X}\n" if n == 1 else recent, recent], (n, between)


def test_build_mapping_tags_the_newest_n_of_a_newest_first_list(_tmp):
    """build_mapping's recent slice, its skip of trailered commits and --between's anchoring, without the rebase."""
    with mock.patch.object(_RA, "get_all_trailers", lambda: {"c": "T"}):
        for n, want in ((1, {"d": "R", "b": "O", "a": "O"}), (2, {"d": "R", "b": "O", "a": "O"}), (3, {"d": "R", "b": "R", "a": "O"})):
            assert _RA.build_mapping(list("dcba"), n, "R", "O") == want, n
    for n, have, want in ((1, "abe", "dc"), (0, "ab", ""), (1, "e", ""), (1, "ce", "d")):  # --between: recent block anchors, ends do not
        with mock.patch.object(_RA, "get_all_trailers", return_value=dict.fromkeys(have, "T")):
            assert set(_RA.build_mapping(list("edcba"), n, "R", "O", between=True)) == set(want), (n, have)


def test_a_trailer_block_missing_from_its_message_is_refused(_tmp):
    """Writing around a block the message lacks would garble the message."""
    try:
        _util.load(os.path.join(_util.SCRIPTS, "_trailers.py")).with_trailer("one\n", "Key: v\n", X)
    except ValueError:
        return
    raise AssertionError("with_trailer wrote around a block the message does not hold")


def main():
    return _util.runner(_util.collect(globals()), tmp_prefix="reauthor_")


if __name__ == "__main__":
    raise SystemExit(main())
