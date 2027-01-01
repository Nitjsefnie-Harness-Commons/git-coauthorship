# git-coauthorship

Audit and rewrite Co-Authored-By and author trailers in agent-authored git
history.

## Install

Not on PyPI. Every release publishes the wheel with a `SHA256SUMS` file beside
it, and checking against it is the point: fetching "the newest release" is
otherwise a promise about a URL, not about the artifact CI built. Replace
`<version>` with the version number of the release to install, without the
leading `v`: `1.2.1` for the release tagged `v1.2.1` on the Releases page.

```sh
gh release download v<version> --repo Nitjsefnie-Harness-Commons/git-coauthorship
sha256sum -c SHA256SUMS
pip install ./git_coauthorship-<version>-py3-none-any.whl
```

| Tool | Purpose |
|---|---|
| `reauthor` | Fill or rewrite co-author trailers and author/committer identities |
| `author-stats` | Report author tallies, co-author trailers, and missing trailers |

Each takes `--help`, and each reports its own version with `--version`.

## Development

```sh
python3 -m pytest tests/                                         # the suite
python3 -m pytest -n auto tests/                                 # the same, across pytest-xdist workers
git ls-files -co --exclude-standard '*.py' | xargs pylint        # lint
git ls-files -co --exclude-standard '*.py' | xargs pycodestyle   # lint
pyright                                                          # types
for m in requirements*.txt; do pip-audit --disable-pip -r "$m"; done # audit
actionlint .github/workflows/*.yml && zizmor .github/workflows/  # workflows
```

`pip install --require-hashes -r requirements-dev.txt`, then the same with
`requirements-test.txt` (one manifest per command), gets the hash-pinned
toolchain CI runs, resolved for every platform on Python 3.14; each CI
tool has its own `requirements-*.txt`. The suite commands need
`requirements-test.txt`, which holds pytest and pytest-xdist.

The end-to-end rewrite tests need git-filter-repo (`requirements-filter-repo.txt`
holds it alone; `requirements-test.txt` includes it) and skip without it. With
`GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO=1`, which CI sets, a missing one fails
them instead; any other value, or none, keeps the skip.

Use `-co --exclude-standard`, not a bare `git ls-files`: a brand-new
module is untracked until you stage it, and pylint would otherwise report
a clean run over every file except the one you just wrote.

Coverage of one serial pytest process, child processes included:

```sh
GIT_COAUTHORSHIP_REQUIRE_FILTER_REPO=1 python3 -m coverage run --rcfile=.coveragerc --parallel-mode --source=git_coauthorship -m pytest tests/
python3 -m coverage combine && python3 -m coverage report
```

`.coveragerc` sets `patch = subprocess`, so the tool processes the tests start
count too, each into a data file of its own until `coverage combine` merges
them, and `requirements-test.txt` brings git-filter-repo, so the end-to-end
rewrite tests run instead of skipping. CI measures coverage through
`Nitjsefnie-Actions/test-ratchet` instead: its `report` job gates the
`ubuntu-latest-py3.15` cell against the floor committed in
`.github/ci-thresholds.json`, a floor that only rises, comments on the pull
request, and on a push to `main` commits the raised records with the
`main-push` environment's deploy key.

### CI

| Workflow | What it does |
| --- | --- |
| `tests` | Every pull request and every push to `main` not limited to Markdown, `LICENSE` or `.gitignore`, like `lint` and `types`, so each commit gets one run. `Nitjsefnie-Actions/test-ratchet`'s `plan`, `test` and `report` jobs: pytest across every OS × Python pair, serially (`-n 0`) and then across pytest-xdist workers, each with git-filter-repo installed and required and, outside Windows, coverage measured (Windows cells run pytest directly until Nitjsefnie-Actions/test-ratchet#131 is fixed), then `report`, which gates one cell's coverage against its floor; plus the `perf` instruction-count gate below. |
| `lint` / `types` | pylint + pycodestyle, and pyright. The `pycodestyle` job, a required check, also runs `Nitjsefnie-Actions/freshness`: it fails a pull request whose head lacks a commit of the default branch that touches a file a required check reads. |
| `codeql` | Security analysis of the Python package and the workflows (`actions`). Findings go to the Security tab, never the build. Runs on every push to any branch, whatever files it touches, and on fork pull requests; a pull request from this repository skips it, as its head's push already published `analyze (python)`. Weekly cron on top of push, because a query published today would otherwise only ever run against files touched after it shipped. |
| `audit` | `Nitjsefnie-Actions/dependency-audit`: `pip-audit` over every requirements manifest, each audited alone, each of which hash-pins its tool's full transitive tree. A push to any branch and every pull request run it, and `workflow_call` lets another workflow call it as a job. **Daily** cron: this answers "is a version we froze months ago still safe", and that answer changes with no commit here to hang it on. |
| `scorecard` | OpenSSF Scorecard on the default branch, weekly and by dispatch; results go to the Security tab. A trend signal, not a gate. |
| `actionlint` | Every pull request, checked out at its head rather than GitHub's test merge, and every push to `main` (a push or manual dispatch checks out the event's own commit). `actionlint` + `zizmor` over the workflow YAML: a broken workflow does not go red, it silently stops running. Before them, the `.github/scripts` suites (`python3 -m unittest discover -s .github/scripts -p 'test_*.py'`) and two gate-integrity checks: no tracked file carries a merge-conflict marker; no outgoing commit (`origin/main..HEAD`, or a push's `before..HEAD`, through `Nitjsefnie-Actions/commit-scopes`) pairs a workflow-name scope with a type other than `ci`. Last, `Nitjsefnie-Actions/secret-scan`: gitleaks over the whole git history and the checked-out working tree. No aggregate check exists, so this job hosts the scan: requiring its `actionlint` check makes the scan gate merges. |
| `secrets` | Daily cron and manual dispatch: the same `Nitjsefnie-Actions/secret-scan` run, so the scan runs on days no pull request or `main` push does. |
| `tag` | Runs on every push to `main` the gates run on. When `__version__` has no `v<version>` tag yet, a read-only `release-readiness` job waits up to 5 hours for the named gate checks to succeed and every other check on that commit to pass; then the `tag` job, the only one that can write, creates the tag through the API and starts `release`. A failed check stops the wait at once. A job GitHub cancelled because no runner took it does not, and the log names the `gh run rerun` command that runs it again. A bump whose own commit was red is tagged by the later commit that turns `main` green. A push that leaves an already-tagged version unchanged ends green without tagging. |
| `release` | Fires on that tag, pushed or dispatched: `release-build` runs every suite and builds the wheel with `SHA256SUMS` beside it, read-only; `release-gates` waits for the same named gates on the tagged commit; only then does `release-publish`, which runs no repository code, verify the checksums and attach both. |
| `claim` | `Nitjsefnie-Actions/claim`: `/claim` assigns the commenter to an open, unassigned issue; `/unclaim` (or `/release`) removes the commenter's own assignment. |
| `pr gate` | `Nitjsefnie-Actions/pr-gate`: checks a pull-request description against `.github/PULL_REQUEST_TEMPLATE.md` and its assigned issues, plus commit attribution and Conventional Commits subjects. |
| `comment share` | `Nitjsefnie-Actions/comment-ratchet`: gates each tracked source file's comment share (target 15%) against `.github/comment-share.json`; the default branch commits its own tightened records. |
| `size baseline` | `Nitjsefnie-Actions/size-ratchet`: gates file line counts against per-type ceilings and `.github/size-baseline.json`, and budgets the `tests/` tree's total; the default branch commits its own records. |
| `test-ratchet comment` | test-ratchet's `report` after a `tests` run of a fork's or Dependabot's pull request (a fork's own run cannot comment): it writes the coverage comment from that run's artifacts, checking out and running nothing from the pull request. |
| `ratchet push` | After a green `tests` push run on `main`, commits the lowered performance budget that run staged as an artifact, with the `main-push` environment's deploy key. It checks out no code and runs nothing from the tree, and drops the change when `main` has moved on anything but the records. |
| `pin test screen` | `Nitjsefnie-Actions/pin-guard`: lists test lines that assert on a pinned dependency version as review comments; not a gate. |

**The performance gate counts instructions, never time.** The `tests`
workflow's `perf` job builds a fixed 20,000-commit history with
`git fast-import` (`.github/scripts/perf_history.py`), then runs each
declared workload under valgrind callgrind: `author-stats` over the whole
history, and `reauthor --older`'s gap mapping, built as `main()` builds it
and stopped before git-filter-repo rewrites anything. The count runs in the
image `docker/perf/Dockerfile` builds: Python at a pinned digest, with
valgrind and git from the Debian snapshots that base image's own content
dates (the one it names as its source, and the same archives as of its last
`/var/log/dpkg.log` entry), and every package the base ships held at its
installed version, so the digest fixes every package and none of the base's
packages moves. A toolchain change is therefore always a commit, Dependabot's
digest bump included: its pull request reads "not compared" until it carries
the rebaseline commit. A base those snapshots cannot extend without moving one
of its packages (valgrind needs libc6-dbg at its libc6's exact revision) fails
the image build with apt's exit 100, and the bump needs a newer base or a hand
fix. It counts the instructions the Python process retires. git runs uncounted: it is a separate C program, so
its count would move with git releases rather than this code, while the Python side of every git call (spawning it, reading and
parsing its output) is still counted. The gate fails when a count exceeds
its budget in `.github/perf-budgets.json` by more than `tolerance_pct`, when
a declared workload is missing from the measurement or an undeclared one
appears, or when the image, its Python, valgrind or libc (package revisions
included) is not the one the budget records. Every green push to `main` lowers a budget
its workload now undercuts by more than half the tolerance, through
`ratchet push`; nothing raises one automatically. A raise is its own commit,
touching only the budget file, carrying a
`Budget-Raise: .github/perf-budgets.json <key> <from> -> <to>` line for each
raised key, and a count may end a pull request or push above where it
started only as high as such a declared step took it:
`perf_budget.py rebaseline` rewrites the budget from a run's
`perf-measurement` artifact and prints those lines. Exit 3 means the
harness broke, never that a budget was exceeded.

**Releasing = bumping `__version__`.** `tag` creates the tag, `release`
publishes from it. Nothing bumps the version automatically: deciding
patch-vs-minor is a judgement about what changed.

**Actions are hash-pinned**, with the version in a trailing comment. Do
not "tidy" one back to `@v4`: a tag is a moving pointer, and these jobs
run with a repository token. Dependabot keeps the hashes current.

**Both ratchets run with `require-tight: 'false'`**, the value the shared
actions' READMEs ship: a pull request that loosens a record is not asked to
lower it, and the default branch's run commits the tightened records itself
with the deploy key.

**`.gitignore` is deny-by-default**: `*` first, then each shipped path
named back. `build/`, `dist/` and `*.egg-info/` need no rules at all now —
they are simply never named back. A new file of an unlisted type is
invisible to git and will NOT appear in `git status`;
`git check-ignore -v <path>` names the rule hiding it. Never "fix" it by
loosening the leading `*`.
