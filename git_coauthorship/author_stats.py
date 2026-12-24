#!/usr/bin/env python3
"""Authorship stats for git history — authors AND co-author trailers.

This standalone package provides the read-only reporting half of the
git-coauthorship wheel. It complements `reauthor.py`, which rewrites history,
without changing any commits itself.

Read-only counterpart to `reauthor.py` (which rewrites history to fill
gaps and correct identities). This script only reports — it never touches
commits.

Default output is a summary: total commits, how many carry a
`Co-Authored-By:` trailer, how many don't, a per-AUTHOR breakdown (the git
author field, `Name <email>`, shortlog-style), and a per-trailer breakdown
(commit counts grouped by co-author, with a `(none)` bucket for the gaps).

The two breakdowns answer different questions. The author tally is who git
records as writing each commit; the trailer tally is which agents assisted.
An agent appearing in the AUTHOR list is a misattribution — that is what
`reauthor.py --reauthor` corrects.

  --list      list every commit with its trailer (or MISSING)
  --missing   list only the commits with no Co-Authored-By trailer

Both helpers are independent — pass either, both, or neither.

Trailer detection is case-insensitive on the key (`co-authored-by:`), so
GitHub-style `Co-authored-by:` counts as co-authored; `reauthor.py` judges
co-authorship exactly as this does.

A GitHub bot's commit (author `<name>[bot]`, email
`[<id>+]<name>[bot]@users.noreply.github.com`) is exempt from the co-author
rule but stays in every tally, marked exempt in the summary and the
`--missing` list.

Exit status: 0 if every non-bot commit in range is co-authored, 1 if any
is not, 2 on error (git missing or unable to start, git log timing out, not
a repo, bad range). The 0/1 split lets this gate a pre-push hook or CI step.

Examples
--------
python3 author_stats.py                    # summary, repo at cwd
python3 author_stats.py --missing          # ...and list the offenders
python3 author_stats.py --list             # ...and list every commit
python3 author_stats.py -C /path/to/repo   # another repo
python3 author_stats.py abc1234..HEAD      # only commits after abc1234
                                             # (skip pre-AI history)
"""

import argparse
import os
import re
import subprocess
import sys

if __package__:
    from ._trailers import COAUTHOR, GIT
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _trailers import COAUTHOR, GIT

__version__ = "1.1.0"

# NUL separates fields: git refuses to commit text containing NUL, unlike 0x1f / 0x1e, which a commit message can quote.
_SEP = b"\x00"

# The name excludes `+`, so only a numeric `<id>+` may prefix it.
_BOT_EMAIL = re.compile(
    r"(?:\d+\+)?[^@+]+\[bot\]@(?i:users\.noreply\.github\.com)", re.ASCII)


def git_log_records(repo, revrange):
    # `trailers` is the trailer block as git parses it, not the raw message: a
    # `Co-Authored-By:` line with no blank line before it is body text to git and GitHub.
    # Six fields per commit: six NULs per commit in the stream.
    fmt = "%H%x00%an%x00%ae%x00%ad%x00%s%x00%(trailers:only,unfold)"
    cmd = [*GIT]
    if repo:
        cmd += ["-C", repo]
    cmd += ["log", "-z", f"--format={fmt}", "--date=short"]
    if revrange:
        cmd.append(revrange)
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True, timeout=120)
    except FileNotFoundError:
        print("ERROR: git not found on PATH.", file=sys.stderr)
        sys.exit(2)
    except OSError as exc:
        print(f"ERROR: git could not be started: {exc.strerror}", file=sys.stderr)
        sys.exit(2)
    except subprocess.TimeoutExpired as exc:
        print(f"ERROR: git log did not finish within {exc.timeout} seconds.", file=sys.stderr)
        sys.exit(2)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", "replace").strip()
        print(f"ERROR: git log failed: {detail}", file=sys.stderr)
        sys.exit(2)

    # Split before decoding so odd UTF-8 in a field cannot corrupt the separator search.
    tokens = proc.stdout.split(_SEP)
    # The stream ends with a NUL, so the final token is empty.
    if tokens and not tokens[-1]:
        tokens.pop()

    records = []
    # A malformed tail is silently dropped.
    for i in range(0, len(tokens) - len(tokens) % 6, 6):
        h, an, ae, ad, s, body = (
            tokens[i].decode("utf-8", "replace"),
            tokens[i + 1].decode("utf-8", "replace"),
            tokens[i + 2].decode("utf-8", "replace"),
            tokens[i + 3].decode("utf-8", "replace"),
            tokens[i + 4].decode("utf-8", "replace"),
            tokens[i + 5].decode("utf-8", "replace"),
        )
        records.append((h, an, ae, ad, s, body))
    return records


def tally_authors(records):
    out = {}
    for rec in records:
        key = f"{rec[1]} <{rec[2]}>"
        out[key] = out.get(key, 0) + 1
    return out


def is_bot_author(name, email):
    # Both must match: anyone can name themselves `x[bot]`, and a bot address under another name is not the automation committing.
    return name.endswith("[bot]") and _BOT_EMAIL.fullmatch(email) is not None


def coauthor_trailers(body):
    return COAUTHOR.findall(body)


def main():
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")  # pyright: ignore[reportAttributeAccessIssue]
        except (AttributeError, ValueError, OSError):
            pass  # not a reconfigurable stream (redirected/piped)
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=f"author_stats {__version__}")
    ap.add_argument(
        "revrange",
        nargs="?",
        default=None,
        help="optional git revision range (e.g. abc1234..HEAD); default is "
        "all history",
    )
    ap.add_argument(
        "--list",
        action="store_true",
        dest="do_list",
        help="list every commit with its trailer (or MISSING)",
    )
    ap.add_argument(
        "--missing",
        action="store_true",
        dest="do_missing",
        help="list only commits with no Co-Authored-By trailer",
    )
    ap.add_argument(
        "-C",
        "--repo",
        metavar="PATH",
        default=None,
        help="run against the repo at PATH instead of the current directory",
    )
    args = ap.parse_args()

    records = git_log_records(args.repo, args.revrange)
    total = len(records)
    if total == 0:
        print("No commits in range.")
        return 0

    missing = []          # (hash, author, date, subject, is_bot)
    by_trailer = {}        # trailer value -> commit count ("(none)" for gaps)
    for h, author, email, date, subject, body in records:
        trailers = coauthor_trailers(body)
        if not trailers:
            missing.append((h, author, date, subject,
                            is_bot_author(author, email)))
            by_trailer["(none)"] = by_trailer.get("(none)", 0) + 1
        else:
            # A multi-trailer commit counts once per distinct trailer.
            for trailer in set(trailers):
                by_trailer[trailer] = by_trailer.get(trailer, 0) + 1

    coauthored = total - len(missing)
    bots = sum(1 for gap in missing if gap[4])
    authors = tally_authors(records)
    exempt = f" ({bots} bot-authored, exempt)" if bots else ""
    print(f"{total} commits, {coauthored} co-authored, {len(missing)} missing"
          f"{exempt}")
    print()
    print(f"By author ({len(authors)} distinct; the git author field):")
    for who, count in sorted(authors.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {count:>5}  {who}")
    print()
    print("By trailer (commits; a commit may carry more than one):")
    for trailer, count in sorted(by_trailer.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {count:>5}  {trailer}")

    if args.do_list:
        print()
        print("ALL COMMITS:")
        for h, author, _email, date, subject, body in records:
            trailers = coauthor_trailers(body)
            tag = trailers[0] if trailers else "MISSING"
            if len(trailers) > 1:
                tag += f" (+{len(trailers) - 1})"
            print(f"  {h[:9]}  {date}  {tag:<40.40}  {subject}")

    if args.do_missing:
        print()
        print("MISSING TRAILER:")
        if not missing:
            print("  (none)")
        for h, author, date, subject, is_bot in missing:
            mark = "  (bot-authored, exempt)" if is_bot else ""
            print(f"  {h[:9]}  {date}  {author:<18.18}  {subject}{mark}")

    return 1 if bots < len(missing) else 0


if __name__ == "__main__":
    sys.exit(main())
