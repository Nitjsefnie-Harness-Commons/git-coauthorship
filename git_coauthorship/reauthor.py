#!/usr/bin/env python3
"""Batch-add or rewrite Co-Authored-By trailers in git history.

This standalone package provides the history-rewrite half of the
git-coauthorship wheel. It is intended for agent-authored repositories and
keeps the original rewrite behavior intact.

--recent   Rebase last N commits; add trailer if missing. N runs from 1 (0
           only beside --stop-at, a no-op) up to the root commit. A range
           holding a merge is refused before anything is touched, so no
           commit a merge brought in gets the trailer. A rebase that fails,
           is interrupted or leaves a commit untagged, and a later pass that
           fails, put the branch back where it was, unless an --all-refs
           pass already rewrote every ref (an ERROR line says so). Local
           changes come back either way.
--older    Fill ALL gaps in the current branch's history. Each gap looks
           backward to the nearest coauthored commit for its author:
             - If that trailer matches --older-inherit REGEX → inherit it
             - Otherwise → use the default --older value
           The default regex is ``Opus`` solely for compatibility with this
           historical Claude workflow; it is not a generic git rule.
           Existing coauthored commits are never touched.
--older-inherit
           Regex selecting which existing boundary trailer --older inherits.
           Default: ``Opus`` (legacy behavior). Use a provider/model regex for
           another history, ``.`` to inherit any non-empty trailer, or ``(?!)``
           to disable inheritance and always use the --older default.
--all      Overwrite every commit in scope with a single trailer.
--rename   Rewrite one co-author identity across history. Every
           `Co-Authored-By: <OLD_NAME> <<OLD_EMAIL>>` trailer becomes
           `Co-Authored-By: <NEW_NAME> <<NEW_EMAIL>>`. Case-insensitive
           on the trailer key. Commits without the old trailer keep their
           message, but every DESCENDANT of a rewritten commit gets a new
           SHA, so the scope is a blast radius and not just a match count.
           Scoped to the current branch unless --all-refs is given; it
           prints the refs and the match count before touching anything,
           and --dry-run stops after printing.
--all-refs Modifier for --older, --all, --rename, --reauthor and
           --recommitter, which otherwise rewrite only the current branch
           and print that scope first: rewrite every ref in the repository
           (--older still fills only the current branch's gaps, so a commit
           only on another ref keeps its message). Refused without one of
           them; --recent rebases only the current branch. Reflogs are
           expired and pre-rewrite objects pruned, so a branch nobody named
           comes back with a new SHA and no local way to recover the old
           one — in a checkout shared through `git worktree` that moves
           every other session's HEAD. --stop-at overrides it, bounding the
           pass to <stop>..HEAD.
--dry-run  Modifier for --rename: print the scope preflight and exit
           without rewriting anything.
--reauthor Overwrite the git AUTHOR of every commit whose author matches
           <OLD_NAME> <<OLD_EMAIL>> to <NEW_NAME> <<NEW_EMAIL>>. Author
           field only — committer and co-author trailers are untouched.
           For cleaning up commits where an agent was recorded as the
           author instead of a co-author. It does NOT add a co-author
           trailer; pair it with --older or a manual pass if the agent
           also needs to appear as Co-Authored-By.
--recommitter
           Same as --reauthor but for the COMMITTER field. Matches on the
           committer identity, not the author's — a web-merged PR is
           authored by a person and committed by `GitHub
           <noreply@github.com>`, so the two fields need separate passes.
           Author field and co-author trailers are untouched.
           Both identity modes preflight exact matches. Zero matches skip
           git-filter-repo entirely; a nonzero pass prints its match count and
           warns that filter-repo strips GPG signatures before rewriting.
--between  Modifier for --older: fill only INTERIOR gaps — runs of
           un-trailered commits bracketed by a co-authored commit on
           BOTH sides. The oldest pre-AI run (nothing co-authored older
           than it) and any newest-end gap are left untouched. Stops
           filling once it runs out of co-authored commits to anchor
           against — auto-protects pre-AI history without --stop-at.
--stop-at  Boundary commit (exclusive). No commit at-or-older than this
           hash is touched by --recent / --older / --all / --rename.
           Also applies to --reauthor / --recommitter.
           Useful for repos that have pre-AI history to leave alone.
--before   Modifier for --rename: restrict the rename to commits whose
           AUTHOR date is strictly before WHEN (unix epoch or ISO-8601;
           naive ISO is read as UTC). Author date is used because it
           records when the work happened and survives rebases.
--after    Modifier for --rename: restrict to commits whose AUTHOR date is
           at-or-after WHEN. Combine with --before for a half-open window
           [after, before). Intersects with --stop-at when both are given.

Examples
--------
# Last 6 by Kimi; legacy default inherits the nearest backward Opus trailer:
python3 reauthor.py \\
    --recent 6 "Kimi K2.6" "noreply@kimi.com" \\
    --older "Claude Opus 4.7" "noreply@anthropic.com" \\
    --push

# Fill gaps but leave anything at-or-before commit `abc1234` untouched:
python3 reauthor.py \\
    --older "Claude Opus 4.7" "noreply@anthropic.com" \\
    --stop-at abc1234

# Fill only interior gaps; leave the pre-AI history at the oldest end alone:
python3 reauthor.py \\
    --older "Claude Opus 4.7" "noreply@anthropic.com" \\
    --between

# In a Kimi-native history, inherit the nearest Kimi boundary instead:
python3 reauthor.py \\
    --older "Kimi K3" "noreply@kimi.com" \\
    --older-inherit "Kimi" \\
    --between

# Fix a mistyped Kimi co-author everywhere it appears:
python3 reauthor.py \\
    --rename "Kimi CLI" "kimi-cli@moonshot.cn" \\
             "Kimi K2.6" "noreply@kimi.com" \\
    --push

# Collapse the committer GitHub stamps a web-merged PR leaves behind:
python3 reauthor.py \\
    --recommitter "GitHub" "noreply@github.com" \\
             "Nitjsefnie" "you@example.com" \\
    --push

# Re-split a blanket rename: revert "Kimi K2.7 Code" back to "Kimi K2.6" only
# on commits authored before the model cutoff (commits at/after keep K2.7 Code):
python3 reauthor.py \\
    --rename "Kimi K2.7 Code" "noreply@kimi.com" \\
             "Kimi K2.6" "noreply@kimi.com" \\
    --before 1781217035 \\
    --push
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from ._lock import run_lock
    from ._push import push, read_lease
    from ._rebase import output_excludes, rebase_recent, recent_range, refuse_lost_output, restore
    from ._scope import announce_scope, refs_args, scope_lines, scope_refs
    from ._trailers import COAUTHOR, GIT, messages, renamed, with_trailer
else:  # run as a script or loaded by path: no package to import it from
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _lock import run_lock
    from _push import push, read_lease
    from _rebase import output_excludes, rebase_recent, recent_range, refuse_lost_output, restore
    from _scope import announce_scope, refs_args, scope_lines, scope_refs
    from _trailers import COAUTHOR, GIT, messages, renamed, with_trailer

__version__ = "1.2.0"


def run(cmd, *, timeout=120, **kwargs):
    # 120s covers normal git plumbing on huge repos; long-running rewrites
    # (filter-repo) take their own timeout explicitly.
    return subprocess.run(cmd, check=True, timeout=timeout, **kwargs)


def _tmp_path(run_dir, name):
    """Sidecar path inside the run's own directory, which main() creates
    private and removes afterwards. Generated filter-repo / rebase-exec code
    receives this path as a JSON-encoded literal — never a hardcoded
    '/tmp/...' string, which broke on Windows."""
    return Path(run_dir) / name


def git(*args, **kwargs):
    return run(["git", *args], **kwargs)


def get_all_commits():
    out = subprocess.check_output(
        ["git", "log", "--format=%H"], timeout=120
    ).decode().strip()
    if not out:
        return []
    return out.split("\n")


def resolve_stop_at(stop_at):
    """Resolve user-supplied hash (possibly short) to full 40-char hash.
    Returns None if `stop_at` is None. Exits with error if hash doesn't
    resolve to a real commit."""
    if stop_at is None:
        return None
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--verify", f"{stop_at}^{{commit}}"],
            stderr=subprocess.DEVNULL, timeout=120,
        ).decode().strip()
    except subprocess.CalledProcessError:
        print(f"ERROR: --stop-at hash '{stop_at}' does not resolve to a commit.")
        sys.exit(1)


def commits_after_stop(stop_full):
    """Return commits strictly newer than stop_full (oldest-to-newest order),
    or None if stop_full is None (no filter). Stop commit itself is excluded."""
    if stop_full is None:
        return None
    out = subprocess.check_output(
        ["git", "rev-list", "--reverse", f"{stop_full}..HEAD"], timeout=120
    ).decode().strip()
    if not out:
        return []
    return out.split("\n")


def parse_when(s):
    """Parse a --before/--after value into an integer UTC epoch, or None.

    Accepts a raw unix epoch (all-digits, optional fraction) or an ISO-8601
    timestamp. A naive ISO value (no offset) is read as UTC, matching the
    convention of the kimi model-cutoff source (kimi-dash parse.py)."""
    if s is None:
        return None
    s = s.strip()
    try:
        return int(float(s))
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        print(f"ERROR: --before/--after value '{s}' is neither a unix epoch nor ISO-8601.")
        sys.exit(1)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def commits_in_window(before=None, after=None):
    """Return the set of commit hashes whose AUTHOR date falls in the window:
    author_epoch < before (if given) AND author_epoch >= after (if given).

    Returns None when neither bound is given (i.e. no restriction). Author
    date (%at) is used rather than committer date because it records when the
    work happened and is preserved across rebases / filter-repo rewrites,
    whereas committer date is reset by a rewrite."""
    if before is None and after is None:
        return None
    out = subprocess.check_output(
        ["git", "log", "--format=%H %at"], timeout=120
    ).decode().strip()
    scope = set()
    if not out:
        return scope
    for line in out.split("\n"):
        h, _, at = line.partition(" ")
        try:
            ts = int(at)
        except ValueError:
            continue
        if before is not None and ts >= before:
            continue
        if after is not None and ts < after:
            continue
        scope.add(h)
    return scope


def get_all_trailers():
    """hash -> first co-author trailer line git parses (or None) for EVERY
    commit, from one `git log -z` pass, so a commit is co-authored exactly
    when author_stats.py counts it. Replaces the old per-commit `git log -1`
    subprocess (O(n) process spawns on --older over full history). NUL field
    separator is safe: git refuses to commit text containing NUL (same format
    trick as author_stats.py)."""
    out = subprocess.check_output(
        [*GIT, "log", "-z", "--format=%H%x00%(trailers:only,unfold)"],
        timeout=300)
    tokens = out.split(b"\x00")
    if tokens and not tokens[-1]:
        tokens.pop()
    trailers = {}
    for i in range(0, len(tokens) - len(tokens) % 2, 2):
        h = tokens[i].decode("utf-8", "replace")
        body = tokens[i + 1].decode("utf-8", "replace")
        found = COAUTHOR.search(body)
        trailers[h] = found and found.group()
    return trailers


def build_trailer(name, email):
    return f"Co-Authored-By: {name} <{email}>"


def matches_inherited_trailer(trailer, pattern):
    """Whether an existing boundary trailer should propagate across a gap.

    ``Opus`` is the CLI default only to preserve the script's pre-option
    behavior. Keeping the matcher explicit here prevents provider policy from
    masquerading as a general history-rewrite invariant.
    """
    return bool(trailer and pattern and re.search(pattern, trailer))


def _stash_tip():
    return subprocess.run(["git", "rev-parse", "-q", "--verify", "refs/stash"],
                          capture_output=True, check=False, timeout=60).stdout


def stash_if_needed():
    """Stash tracked and untracked changes -> whether this run made a stash
    entry. An untracked file the caller redirected this run's output into
    stays put and keeps receiving it (git 2.27.x stashes it anyway); no
    stash entry made earlier is popped."""
    before = _stash_tip()
    saved = git("stash", "push", "-u", "-m", "reauthor auto-stash", "--", *output_excludes(),
                stdout=subprocess.PIPE, text=True).stdout
    made = _stash_tip() != before
    if made:  # a clean tree makes git say "No local changes to save"
        print(saved, end="")
    return made


def pop_stash():
    result = subprocess.run(["git", "stash", "pop"], capture_output=True,
                            check=False, timeout=60)
    if result.returncode != 0:
        print("[warn] Could not auto-pop stash. Run `git stash pop` manually.")
    else:
        print("[stash] Restored working directory.")


def build_mapping(commits, recent_n, recent_trailer, older_default_trailer,
                  stop_full=None, between=False, inherit_pattern="Opus"):
    """Return dict: commit_hash -> full trailer line to append.

    If `stop_full` is set, commits at-or-before that hash are excluded from
    the mapping (never touched).

    `between=True` fills only INTERIOR gaps — runs of un-trailered commits
    that have a co-authored commit on BOTH sides. The two end gaps (the
    oldest pre-AI run, and any newest-end run) are left untouched, since
    each is anchored on only one side. This auto-protects pre-AI history
    without needing an explicit --stop-at hash."""
    # Filter out commits at-or-before stop_full.
    if stop_full is not None:
        newer = set(commits_after_stop(stop_full) or [])
        commits = [c for c in commits if c in newer]

    mapping = {}
    trailer_by_hash = get_all_trailers()

    # Recent commits (newest N; `commits` is newest first)
    if recent_n > 0:
        recent_hashes = commits[:recent_n]
        rest = commits[recent_n:]
        for h in recent_hashes:
            if trailer_by_hash.get(h) is None:
                mapping[h] = recent_trailer
    else:
        rest = commits

    # Older commits: walk 'rest', filling each gap with its boundary trailer.
    boundary = older_default_trailer
    gap = []
    seen_trailer = False  # have we passed a co-authored commit yet?

    for h in reversed(rest):
        existing = trailer_by_hash.get(h)
        if existing:
            # This commit anchors the open gap on one side. The gap is
            # INTERIOR iff a co-authored commit was already seen on the
            # other side. --between fills interior gaps only; a gap with
            # no prior co-authored commit is an end gap and is skipped.
            if gap:
                if not between or seen_trailer:
                    for g in gap:
                        mapping[g] = boundary
                gap = []
            seen_trailer = True
            # Only caller-selected boundary identities propagate across gaps.
            if matches_inherited_trailer(existing, inherit_pattern):
                boundary = existing
        else:
            gap.append(h)

    # The trailing gap is anchored on one side, so --between leaves it alone,
    # unless the recent block (co-authored by now) anchors its newer side.
    if gap and (not between or seen_trailer and commits[:recent_n]):
        for g in gap:
            mapping[g] = boundary

    return mapping


_ORIGIN_CONFIG = None
_BRANCH_TRACKING = None


def _config_values(key):
    try:
        raw = subprocess.check_output(
            ["git", "config", "--local", "--no-includes", "--null",
             "--get-all", key],
            stderr=subprocess.DEVNULL, timeout=60,
        )
    except subprocess.CalledProcessError:
        return []
    values = raw.split(b"\x00")
    if values and not values[-1]:
        values.pop()
    return [value.decode("utf-8", "replace") for value in values]


def _unset_config(key):
    result = subprocess.run(
        ["git", "config", "--local", "--no-includes", "--unset-all", key],
        capture_output=True,
        check=False, timeout=60)
    if result.returncode not in (0, 5):
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr)


def _config_keys(pattern):
    try:
        raw = subprocess.check_output(
            ["git", "config", "--local", "--no-includes", "--null",
             "--name-only", "--get-regexp", pattern],
            stderr=subprocess.DEVNULL, timeout=60)
    except subprocess.CalledProcessError:
        return []
    return [key.decode("utf-8", "replace")
            for key in raw.split(b"\x00") if key]


def _save_origin():
    global _ORIGIN_CONFIG, _BRANCH_TRACKING
    keys = _config_keys(r"^remote\.origin\.")
    _ORIGIN_CONFIG = {key: _config_values(key) for key in dict.fromkeys(keys)}
    try:
        branch = subprocess.check_output(
            ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=60,
        ).decode().strip()
    except subprocess.CalledProcessError:
        branch = None
    _BRANCH_TRACKING = {
        "branch": branch,
        "remote": _config_values(f"branch.{branch}.remote") if branch else [],
        "merge": _config_values(f"branch.{branch}.merge") if branch else [],
        "pushRemote": _config_values(f"branch.{branch}.pushRemote")
        if branch else [],
    }


def _restore_origin():
    origin = _ORIGIN_CONFIG or {}
    if origin:
        current = _config_keys(r"^remote\.origin\.")
        for key in dict.fromkeys([*current, *origin]):
            _unset_config(key)
        for key, values in origin.items():
            for value in values:
                subprocess.run(
                    ["git", "config", "--local", "--no-includes", "--add",
                     key, value], check=True, timeout=60)
    tracking = _BRANCH_TRACKING or {}
    branch = tracking.get("branch")
    if not branch:
        return
    for key in ("remote", "merge", "pushRemote"):
        config_key = f"branch.{branch}.{key}"
        _unset_config(config_key)
        for value in tracking.get(key, []):
            subprocess.run(
                ["git", "config", "--local", "--no-includes", "--add",
                 config_key, value], check=True, timeout=60)


def _run_filter_repo(command):
    """Run one filter-repo transaction and always restore Git configuration."""
    _save_origin()
    result = None
    run_error = None
    restore_error = None
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, input="n\n", check=False,
            timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as exc:
        run_error = exc
    try:
        _restore_origin()
    except (OSError, subprocess.SubprocessError) as exc:
        restore_error = exc

    if run_error is not None:
        print(f"ERROR: git-filter-repo could not complete: {run_error}")
    elif result.returncode != 0:  # pyright: ignore[reportOptionalMemberAccess]
        print("ERROR: git-filter-repo failed:")
        print(result.stderr)  # pyright: ignore[reportOptionalMemberAccess]
    if restore_error is not None:
        print(f"ERROR: could not restore Git remote/upstream configuration: "
              f"{restore_error}")
    if run_error is not None or result.returncode != 0 or restore_error is not None:  # pyright: ignore[reportOptionalMemberAccess]
        sys.exit(1)
    return result


def _require_filter_repo(flags):
    """Exit 1 with the ERROR line unless `git-filter-repo --help` succeeds."""
    try:
        found = subprocess.run(["git-filter-repo", "--help"],
                               capture_output=True, check=False).returncode == 0
    except OSError:  # an absent program raises instead of returning a status
        found = False
    if not found:
        print(f"ERROR: git-filter-repo is required for {flags} but is not installed.")
        sys.exit(1)


def filter_repo_with_mapping(run_dir, mapping, stop_full=None, all_refs=False,
                             replace=False):
    if not mapping:
        print("[filter-repo] No matching commits; history left untouched.")
        return
    _require_filter_repo("--older / --all")

    texts = messages("--all" if all_refs else "HEAD")
    for h, trailer in mapping.items():  # a block the message lacks is refused here, before filter-repo
        with_trailer(*texts[h], trailer, replace)
    _rewrite_messages(run_dir, {h: [*_block_at(*texts[h]), "with_trailer", trailer, replace]
                                for h, trailer in mapping.items()}, stop_full, all_refs)


def _block_at(message, block):
    return [message.rfind("\n" + block) + 1 if block else len(message), len(block)]


def _rewrite_messages(run_dir, edits, stop_full, all_refs):
    """Run filter-repo applying `edits[hash]` = [trailer block start, its
    length, a _trailers function, its other arguments] to each listed
    message as filter-repo hands it over: its hashes are translated by then,
    at the same length, so the block is where it was and the rest keeps them."""
    map_path = _tmp_path(run_dir, "map.json")
    map_path.write_text(json.dumps(edits), encoding="utf-8")
    # git-filter-repo takes the function BODY; paths go in as JSON literals.
    callbacks = []
    for kind in ("commit", "tag"):
        path = _tmp_path(run_dir, f"{kind}_callback.py")
        path.write_text(
            f'obj = {kind}\n'
            'import importlib.util, json\n'
            'if "_edits" not in globals():\n'
            f'    spec = importlib.util.spec_from_file_location("_coauthor_trailers", {json.dumps(with_trailer.__code__.co_filename)})\n'
            '    globals()["_trailers"] = importlib.util.module_from_spec(spec)\n'
            '    spec.loader.exec_module(_trailers)\n'
            f'    globals()["_edits"] = json.load(open({json.dumps(str(map_path))}, encoding="utf-8"))\n'
            'edit = _edits.get((obj.original_id or b"").decode())\n'
            'if edit is not None:\n'
            '    text = obj.message.decode("utf-8", "surrogateescape")\n'
            '    text = getattr(_trailers, edit[2])(text, text[edit[0]:edit[0] + edit[1]], *edit[3:])\n'
            '    obj.message = text.encode("utf-8", "surrogateescape")\n', encoding="utf-8")
        callbacks += [f"--{kind}-callback", str(path)]
    _run_filter_repo(["git-filter-repo", "--force", *refs_args(stop_full, all_refs), *callbacks])


def filter_all(run_dir, name, email, stop_full=None, all_refs=False):
    trailer_line = build_trailer(name, email)
    if stop_full is None:
        # Every commit filter-repo's scope reaches gets the trailer.
        newer = subprocess.check_output(
            ["git", "rev-list", "--all" if all_refs else "HEAD"],
            timeout=120).decode().split()
        filter_repo_with_mapping(run_dir, dict.fromkeys(newer, trailer_line),
                                 all_refs=all_refs, replace=True)
        return
    # Bounded path: build a mapping of {commit_id: trailer} for commits
    # newer than stop_full; mapping membership keeps the callback stop-aware.
    newer = commits_after_stop(stop_full) or []
    mapping = {h: trailer_line for h in newer}
    if not mapping:
        print("[stop-at] No commits newer than stop boundary — nothing to do.")
        return
    print(f"[filter-repo] --all bounded by stop-at: {len(mapping)} commits will be rewritten.")
    filter_repo_with_mapping(run_dir, mapping, stop_full=stop_full, replace=True)


def tag_messages():
    """As messages(), for every tag object, nested ones too."""
    ids = [line[4:] for line in subprocess.check_output(
        ["git", "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)"],
        text=True, timeout=300).splitlines() if line.startswith("tag ")]
    object_format, objects = subprocess.check_output(
        ["git", "rev-parse", "--show-object-format", "--path-format=absolute", "--git-path", "objects"],
        text=True, timeout=60).splitlines()
    # drop what locates this repository; its objects stay reachable through the alternates file
    throwaway_env = {k: v for k, v in os.environ.items() if k not in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY", "GIT_REPLACE_REF_BASE")}
    with tempfile.TemporaryDirectory() as refs:  # a ref per object, for git's own parse
        git = [*GIT, "-c", f"core.hooksPath={os.devnull}", f"--git-dir={refs}"]
        subprocess.run([*git, "init", "-q", "--bare", "--template=", f"--object-format={object_format}"], check=True, timeout=60, env=throwaway_env)
        Path(refs, "objects", "info", "alternates").write_text(objects + "\n", encoding="utf-8")
        subprocess.run([*git, "update-ref", "--stdin"], input="".join(f"create refs/t/{i} {i}\n" for i in ids),
                       text=True, check=True, timeout=300, env=throwaway_env)
        out = subprocess.check_output(
            [*git, "for-each-ref", "--format=%(objectname)%00%(contents)%00%(contents:trailers)%00"],
            timeout=300, env=throwaway_env)
    tokens = out.decode("utf-8", "surrogateescape").split("\0")
    return {tokens[i].lstrip("\n"): (tokens[i + 1], tokens[i + 2]) for i in range(0, len(tokens) - 3, 3)}


def rename_scope(old_name, old_email, new_trailer, all_refs, scope=None):
    """-> ({hash: its _rewrite_messages edit} for each commit in scope whose
    parsed co-author trailers name the old identity, refs the rewrite would
    touch, the same for tag messages under unbounded `all_refs`).

    The rename's blast radius is not its match count: every descendant of a
    rewritten commit is rewritten with it, on every ref in scope. Reporting
    both before acting is what separates 'two commits on my branch' from
    'every branch in a checkout six sessions share'.
    """
    old = re.escape(old_name) + r"[ \t]*<" + re.escape(old_email) + ">"
    try:
        texts = messages("--all" if all_refs else "HEAD")
        tags = tag_messages() if all_refs and scope is None else {}
    except (OSError, subprocess.SubprocessError):
        return None, [], {}
    renames = {}
    for h, (message, block) in {**texts, **tags}.items():
        if (scope is None or h in scope) and renamed(message, block, old, new_trailer) != message:
            renames[h] = [*_block_at(message, block), "renamed", old, new_trailer]
    return ({h: e for h, e in renames.items() if h not in tags}, scope_refs(all_refs),
            {h: e for h, e in renames.items() if h in tags})


def rename_trailer(run_dir, old_name, old_email, new_name, new_email, stop_full=None,
                   restrict=None, all_refs=False, dry_run=False):
    """Rewrite every co-author trailer git parses as `<old_name>
    <<old_email>>` to the new name/email; body text stays. Commits without the
    old trailer keep their message, but every descendant of a rewritten commit
    is rewritten with it — so this is scoped to the current branch unless
    `all_refs` asks for the whole repository, and it prints that scope before
    acting.

    `restrict`, when given, is an explicit set of commit hashes (e.g. an
    author-date window from --before/--after); only those commits are
    considered. It intersects with the --stop-at boundary when both are
    supplied — the effective scope is the intersection of every restriction.

    The edits reach the callback as JSON, never as its source."""
    _require_filter_repo("--rename")

    # Combine the optional restrictions into one scope set: None when neither
    # --stop-at nor a date window applies, otherwise their intersection.
    scope = None
    if stop_full is not None:
        scope = set(commits_after_stop(stop_full) or [])
    if restrict is not None:
        scope = restrict if scope is None else (scope & restrict)
    if scope is not None and not scope:
        print("[scope] No commits in the requested range — nothing to do.")
        return

    renames, refs, tags = rename_scope(old_name, old_email, build_trailer(new_name, new_email),
                                       all_refs and stop_full is None, scope)
    scope_line, untouched = scope_lines("rename", all_refs, refs, stop_full)
    print(scope_line)
    if renames is None:
        print("ERROR: could not read the commits to rename; git did not answer.")
        sys.exit(1)
    print(f"[rename] {len(renames)} commit(s) carry the old trailer; every "
          "descendant of one is rewritten with it.")
    if not renames:
        print("[rename] Nothing to rename — not running filter-repo.")
        return
    if untouched:
        print(untouched)
    if dry_run:
        print("[rename] --dry-run: stopping before any rewrite.")
        return

    _rewrite_messages(run_dir, {**renames, **tags}, stop_full, all_refs)


def matching_identity_commits(field, old_name, old_email, stop_full=None,
                              all_refs=False):
    """Commit hashes whose selected identity exactly matches the old value,
    in the scope the pass rewrites: HEAD, every ref with `all_refs`, and
    only <stop>..HEAD under a stop boundary."""
    if field not in ("author", "committer"):
        raise ValueError(f"field must be 'author' or 'committer', got {field!r}")
    name_field, email_field = (
        ("%an", "%ae") if field == "author" else ("%cn", "%ce")
    )
    fmt = f"%H%x00{name_field}%x00{email_field}"
    out = subprocess.check_output(
        ["git", "log", "--all" if all_refs else "HEAD", "-z",
         f"--format={fmt}"], timeout=120)
    tokens = out.split(b"\x00")
    if tokens and not tokens[-1]:
        tokens.pop()
    allowed = None if stop_full is None else set(
        commits_after_stop(stop_full) or [])
    matches = []
    for i in range(0, len(tokens) - len(tokens) % 3, 3):
        commit = tokens[i].decode("ascii", "replace")
        name = tokens[i + 1].decode("utf-8", "replace")
        email = tokens[i + 2].decode("utf-8", "replace")
        if allowed is not None and commit not in allowed:
            continue
        if name == old_name and email == old_email:
            matches.append(commit)
    return matches


def rewrite_identity(run_dir, field, old_name, old_email, new_name, new_email,
                     stop_full=None, all_refs=False):
    """Overwrite the git identity in `field` ('author' or 'committer') on
    every commit whose identity in THAT SAME field matches
    (old_name, old_email). The other identity field and the co-author
    trailers are left untouched.

    `author` is the 'an agent was recorded as the author instead of a
    co-author' cleanup; it does not add a Co-Authored-By trailer.
    `committer` is the separate pass a web-merged PR needs — GitHub records
    the person as author and `GitHub <noreply@github.com>` as committer, so
    matching on the author identity would never see it.

    Values are passed to the git-filter-repo callback via a JSON sidecar
    so identities containing quotes can't break the generated code."""
    if field not in ("author", "committer"):
        raise ValueError(f"field must be 'author' or 'committer', got {field!r}")
    flag = "--reauthor" if field == "author" else "--recommitter"
    matches = matching_identity_commits(
        field, old_name, old_email, stop_full=stop_full, all_refs=all_refs)
    count = len(matches)
    noun = "commit" if count == 1 else "commits"
    if not matches:
        print(f"[filter-repo] {flag}: 0 matching commits; history left untouched.")
        return
    print(f"[filter-repo] {flag}: {count} matching {noun} will be rewritten.")
    print(
        "[warn] GPG signatures in the processed history will be stripped; "
        "signed commits and their descendants will receive new SHAs."
    )
    _require_filter_repo(flag)

    cfg = {
        "old_name": old_name,
        "old_email": old_email,
        "new_name": new_name,
        "new_email": new_email,
    }
    if stop_full is not None:
        newer = commits_after_stop(stop_full) or []
        if not newer:
            print("[stop-at] No commits newer than stop boundary — nothing to do.")
            return
        cfg["newer"] = newer

    # Field-specific sidecar name: --reauthor and --recommitter can run in
    # the SAME invocation, sharing one run directory.
    cfg_path = _tmp_path(run_dir, f"{field}.json")
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    gate = (
        'commit.original_id.decode() in set(cfg["newer"]) and '
        if stop_full is not None
        else ''
    )
    callback = (
        'import json\n'
        f'cfg = json.load(open({json.dumps(str(cfg_path))}, encoding="utf-8"))\n'
        f'if {gate}commit.{field}_name == cfg["old_name"].encode()'
        f' and commit.{field}_email == cfg["old_email"].encode():\n'
        f'    commit.{field}_name = cfg["new_name"].encode()\n'
        f'    commit.{field}_email = cfg["new_email"].encode()\n'
    )

    _run_filter_repo(["git-filter-repo", "--force",
                      *refs_args(stop_full, all_refs),
                      "--commit-callback", callback])


def reauthor(run_dir, old_name, old_email, new_name, new_email, stop_full=None, all_refs=False):
    """Rewrite the AUTHOR identity. See rewrite_identity()."""
    return rewrite_identity(run_dir, "author", old_name, old_email, new_name, new_email,
                            stop_full=stop_full, all_refs=all_refs)


def recommitter(run_dir, old_name, old_email, new_name, new_email, stop_full=None, all_refs=False):
    """Rewrite the COMMITTER identity. See rewrite_identity()."""
    return rewrite_identity(run_dir, "committer", old_name, old_email, new_name,
                            new_email, stop_full=stop_full, all_refs=all_refs)


def main():
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")  # pyright: ignore[reportAttributeAccessIssue]
        except (AttributeError, ValueError, OSError):
            pass  # not a reconfigurable stream (redirected/piped)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"reauthor {__version__}")
    ap.add_argument("--recent", nargs=3, metavar=("N", "NAME", "EMAIL"))
    ap.add_argument("--older", nargs=2, metavar=("NAME", "EMAIL"))
    ap.add_argument(
        "--older-inherit",
        default="Opus",
        metavar="REGEX",
        help="existing boundary trailers --older may inherit (default: Opus, "
        "the historical heuristic; use '(?!)' to disable)",
    )
    ap.add_argument("--all", nargs=2, metavar=("NAME", "EMAIL"))
    ap.add_argument(
        "--rename",
        nargs=4,
        metavar=("OLD_NAME", "OLD_EMAIL", "NEW_NAME", "NEW_EMAIL"),
    )
    ap.add_argument(
        "--reauthor",
        nargs=4,
        metavar=("OLD_NAME", "OLD_EMAIL", "NEW_NAME", "NEW_EMAIL"),
    )
    ap.add_argument(
        "--recommitter",
        nargs=4,
        metavar=("OLD_NAME", "OLD_EMAIL", "NEW_NAME", "NEW_EMAIL"),
    )
    ap.add_argument(
        "--between",
        action="store_true",
        help="modifier for --older: fill only interior gaps (bracketed by a "
        "co-authored commit on both sides); leave the oldest pre-AI run and "
        "any newest-end gap untouched",
    )
    ap.add_argument(
        "--stop-at",
        metavar="HASH",
        help="Boundary commit (exclusive). Anything at-or-older than HASH "
        "is never modified by any rewrite mode.",
    )
    ap.add_argument(
        "--before",
        metavar="WHEN",
        help="Modifier for --rename: restrict to commits whose AUTHOR date is "
        "strictly before WHEN (unix epoch or ISO-8601; naive ISO = UTC).",
    )
    ap.add_argument(
        "--after",
        metavar="WHEN",
        help="Modifier for --rename: restrict to commits whose AUTHOR date is "
        "at-or-after WHEN (unix epoch or ISO-8601; naive ISO = UTC).",
    )
    ap.add_argument(
        "--all-refs",
        action="store_true",
        help="Modifier for --older, --all, --rename, --reauthor and "
        "--recommitter: rewrite every ref in the repository, not only the "
        "current branch, expiring reflogs and pruning the pre-rewrite "
        "objects (--older still fills gaps on the current branch only). "
        "No effect with --stop-at, which bounds every mode to "
        "<stop>..HEAD on the current branch.",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Modifier for --rename: print the scope preflight and exit.",
    )
    ap.add_argument("--push", action="store_true")
    args = ap.parse_args()

    if not (args.recent or args.older or args.all or args.rename or args.reauthor
            or args.recommitter):
        ap.print_help()
        sys.exit(1)

    try:
        re.compile(args.older_inherit)
    except re.error as exc:
        print(f"ERROR: invalid --older-inherit regex: {exc}")
        sys.exit(1)

    with run_lock():  # taken before any history is read
        _rewrite(args)


def _rewrite(args):
    stop_full = resolve_stop_at(args.stop_at)
    if stop_full is not None:
        short = stop_full[:7]
        print(f"[stop-at] Honoring boundary: nothing at-or-before {short} will be touched.")

    before_epoch = parse_when(args.before)
    after_epoch = parse_when(args.after)
    window = commits_in_window(before_epoch, after_epoch)
    if window is not None and not args.rename:
        print("ERROR: --before/--after currently scope --rename only.")
        sys.exit(1)

    if args.all_refs and not (args.older or args.all or args.rename
                              or args.reauthor or args.recommitter):
        print("ERROR: --all-refs widens --older, --all, --rename, --reauthor "
              "and --recommitter; none of them was given.")
        sys.exit(1)

    if args.dry_run and (not args.rename or args.recent or args.older or args.all
                         or args.reauthor or args.recommitter):  # a pass it cannot stop would rewrite
        print("ERROR: --dry-run currently scopes --rename only.")
        sys.exit(1)

    recent_n = int(args.recent[0]) if args.recent else 0
    rebase_n = recent_range(recent_n, stop_full, commits_after_stop(stop_full) or []) if args.recent else 0
    refuse_lost_output(rebase_n)  # before anything moves

    run_dir = tempfile.mkdtemp(prefix="coauthor_")  # private to this run; removed in the finally below
    dirty, tip = False, None  # tip: the pre-run tip until the passes finish
    try:
        lease = read_lease() if args.push else None
        dirty = stash_if_needed()
        recent_trailer = build_trailer(args.recent[1], args.recent[2]) if args.recent else None
        older_default = build_trailer(args.older[0], args.older[1]) if args.older else None

        if args.recent:
            print(f"[rebase] Tagging last {recent_n} commits with: {recent_trailer}")
            if rebase_n:
                tip = rebase_recent(rebase_n, recent_trailer, get_all_trailers, lambda name: _tmp_path(run_dir, name))

        if args.older:
            commits = get_all_commits()
            mapping = build_mapping(
                commits, recent_n, recent_trailer, older_default,
                stop_full=stop_full, between=args.between,
                inherit_pattern=args.older_inherit,
            )
            scope = "interior gaps only" if args.between else "all gaps"
            print(
                f"[filter-repo] Filling {len(mapping)} commits ({scope}); "
                f"default older = {older_default}; inherit regex = "
                f"{args.older_inherit!r}"
            )
            announce_scope("older", args.all_refs, stop_full)
            filter_repo_with_mapping(run_dir, mapping, stop_full=stop_full, all_refs=args.all_refs)

        if args.all:
            print(f"[filter-repo] Tagging ALL commits with: {build_trailer(args.all[0], args.all[1])}")
            announce_scope("all", args.all_refs, stop_full)
            filter_all(run_dir, args.all[0], args.all[1], stop_full=stop_full, all_refs=args.all_refs)

        if args.rename:
            on, oe, nn, ne = args.rename
            print(
                f"[filter-repo] Renaming co-author: {on} <{oe}>  ->  {nn} <{ne}>"
            )
            if window is not None:
                print(f"[scope] author-date window restricts to {len(window)} commit(s).")
            rename_trailer(run_dir, on, oe, nn, ne, stop_full=stop_full,
                           restrict=window, all_refs=args.all_refs,
                           dry_run=args.dry_run)

        if args.reauthor:
            on, oe, nn, ne = args.reauthor
            print(
                f"[filter-repo] Reauthoring: author {on} <{oe}>  ->  {nn} <{ne}>"
            )
            announce_scope("reauthor", args.all_refs, stop_full)
            reauthor(run_dir, on, oe, nn, ne, stop_full=stop_full, all_refs=args.all_refs)

        if args.recommitter:
            on, oe, nn, ne = args.recommitter
            print(
                f"[filter-repo] Recommitting: committer {on} <{oe}>  ->  {nn} <{ne}>"
            )
            announce_scope("recommitter", args.all_refs, stop_full)
            recommitter(run_dir, on, oe, nn, ne, stop_full=stop_full, all_refs=args.all_refs)

        tip = None
        if args.push:
            push(lease, args.dry_run)

    finally:
        try:
            if tip:  # a pass failed: the branch goes back before the pop
                restore(tip)
            if dirty:
                pop_stash()
        finally:
            shutil.rmtree(run_dir)

    print("Done.")


if __name__ == "__main__":
    main()
