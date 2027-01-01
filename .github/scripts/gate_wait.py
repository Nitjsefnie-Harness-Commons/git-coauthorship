#!/usr/bin/env python3
"""Wait until a commit's gate checks have succeeded and every other check
from its push runs has passed; refuse at once when one did not."""
import argparse
import json
import subprocess
import sys
import time
from typing import Any, Callable

# Check-run names exactly as GitHub publishes them. The `test` cells are not
# listed: plan's output names them, and `report`, which needs every one, ends
# only after they do; they are judged with every other check.
REQUIRED_GATES = (
    "actionlint", "pip-audit", "analyze (actions)", "analyze (python)",
    "pycodestyle", "pylint", "pyright", "wheel", "plan", "report", "perf",
)

PASSING = ("success", "skipped", "neutral")
# A job ends at six hours; a poll a minute keeps to its token's hourly limit.
DEADLINE_SECONDS = 5 * 3600
POLL_SECONDS = 60
PAGE = 100

Fetch = Callable[[str], dict[str, Any]]
Row = tuple[str, str, str]


class GateWaitError(Exception):
    """The checks could not be read."""


def gh_get(path: str) -> dict[str, Any]:
    done = subprocess.run(["gh", "api", "-H", "Cache-Control: no-cache", path],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise GateWaitError(f"`gh api {path}` exited {done.returncode}: "
                            f"{done.stderr.strip() or 'no output'}")
    try:
        return json.loads(done.stdout)
    except ValueError as error:
        raise GateWaitError(f"`gh api {path}` printed no JSON: {error}") from error


def listing(fetch: Fetch, path: str, key: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    separator = "&" if "?" in path else "?"
    page = 1
    while True:
        batch = fetch(f"{path}{separator}per_page={PAGE}&page={page}")[key]
        items.extend(batch)
        if len(batch) < PAGE:
            return items
        page += 1


def unserved(fetch: Fetch, repo: str, run: dict[str, Any]) -> dict[int, str]:
    """The run's checks GitHub cancelled because no runner took the job, and one verdict red only
    through them, by id: a re-run can still turn them green."""
    # A cancelled run leaves the same job records.
    if run["conclusion"] == "cancelled":
        return {}
    jobs = listing(fetch, f"repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs")
    failed = [job for job in jobs if job["status"] == "completed" and job["conclusion"] not in PASSING]
    idle = [job for job in failed if job["conclusion"] == "cancelled"
            and not (job["runner_id"] or job["runner_name"] or job["steps"])]
    verdicts = [job for job in failed if job not in idle]
    # A verdict starts after them. A re-run renews created_at of a carried job, not started_at.
    if not idle or len(verdicts) > 1 or any(
            min(job["created_at"], job["started_at"]) < min(each["completed_at"] for each in idle)
            for job in verdicts):
        return {}
    return dict.fromkeys((job["id"] for job in failed),
                         f"no runner took it: gh run rerun {run['id']} --failed --repo {repo}")


def judged_rows(fetch: Fetch, repo: str, sha: str, exclude: tuple[str, ...], hold: bool = True) -> list[Row]:
    # Check runs first: a run exists before its checks, so every Actions suite
    # read here is in the run listing read next.
    checks = listing(fetch, f"repos/{repo}/commits/{sha}/check-runs", "check_runs")
    runs = listing(fetch, f"repos/{repo}/actions/runs?head_sha={sha}", "workflow_runs")
    run_of = {run["check_suite_id"]: run for run in runs}
    # A check with no workflow run behind it (another app's) is judged too.
    judged = [check for check in checks if check["name"] not in exclude
              and run_of.get(check["check_suite"]["id"], {"event": "push"})["event"] == "push"]
    held: dict[int, str] = {}
    for suite in run_of if hold else ():
        if any(check["check_suite"]["id"] == suite and check["status"] == "completed"
               and check["conclusion"] not in PASSING for check in judged):
            held |= unserved(fetch, repo, run_of[suite])
    return [(held.get(check["id"], check["status"]), check["conclusion"] or "", check["name"])
            for check in judged]


def show(rows: list[Row], heading: str) -> None:
    print(heading)
    for row in rows:
        print("    " + "\t".join(row))


def wait(fetch: Fetch, repo: str, sha: str, exclude: tuple[str, ...],
         required: tuple[str, ...] = REQUIRED_GATES, deadline_seconds: float = DEADLINE_SECONDS,
         clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep, refuse_failed: tuple[str, ...] = ()) -> int:
    end = clock() + deadline_seconds
    red = [row for row in (judged_rows(fetch, repo, sha, (), hold=False) if refuse_failed else [])
           if row[2] in refuse_failed and row[0] == "completed" and row[1] not in PASSING]
    if red:
        show(red, "Refusing: a release would judge these red push-run checks; re-run their run instead:")
        return 1
    while True:
        rows = judged_rows(fetch, repo, sha, exclude)
        bad = [row for row in rows if row[0] == "completed"
               and (row[1] not in PASSING or (row[2] in required and row[1] != "success"))]
        if bad:
            show(bad, f"Refusing {sha}: these did not pass (a required gate must succeed):")
            return 1
        pending = [row for row in rows if row[0] != "completed"]
        reported = {row[2] for row in rows}
        missing = [("not reported", "", name) for name in required if name not in reported]
        if not pending and not missing:
            show(rows, f"Every check on {sha} completed:")
            print("Every required gate succeeded and every other check passed.")
            return 0
        if clock() >= end:
            show(pending + missing, f"Timed out after {deadline_seconds:g} seconds on {sha}; not finished:")
            return 1
        show(pending + missing, "Waiting for:")
        sleep(POLL_SECONDS)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--exclude", action="append", required=True,
                        help="this workflow's own job name, matched exactly; repeat per job")
    parser.add_argument("--refuse-failed", action="append", default=[],
                        help="refuse at once if this job's push-run check ended red; repeat per job")
    parser.add_argument("--deadline-minutes", type=float, default=DEADLINE_SECONDS / 60)
    arguments = parser.parse_args(argv)
    try:
        return wait(gh_get, arguments.repo, arguments.sha, tuple(arguments.exclude),
                    deadline_seconds=arguments.deadline_minutes * 60,
                    refuse_failed=tuple(arguments.refuse_failed))
    except (GateWaitError, KeyError, TypeError) as error:
        print(f"gate wait: cannot read the checks: {error!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
