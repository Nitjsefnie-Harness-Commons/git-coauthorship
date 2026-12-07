"""Run ratchet-push.yml's own `run:` text against a stub `gh`, stub SSH
tools and a local bare repository standing in for GitHub."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("test_publish_release", HERE / "test_publish_release.py")
assert spec is not None and spec.loader is not None
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)
spec = importlib.util.spec_from_file_location("test_release_path", HERE / "test_release_path.py")
assert spec is not None and spec.loader is not None
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

WORKFLOW = (HERE.parent / "workflows" / "ratchet-push.yml").read_text(encoding="utf-8")
LIST = "List the triggering run's ratchet artifacts"
PUSH = "Push the staged records to main"
RECORD = ".github/ci-thresholds.json"
PERF = ".github/perf-budgets.json"
STUB = """
import os, sys
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join([os.path.basename(sys.argv[0])] + sys.argv[1:]) + "\\n")
if os.path.basename(sys.argv[0]) == "gh":
    if os.environ.get("STUB_FAIL"):
        sys.exit("stub: HTTP 502")
    print(os.environ["STUB_NAMES"])
if os.path.basename(sys.argv[0]) == "ssh-agent":
    print("SSH_AGENT_PID=; export SSH_AGENT_PID;")
"""


def document(floor: float, measured: float) -> str:
    return json.dumps({"schema_version": 1, "coverage": {"python": {"floor": floor, "measured": measured}}},
                      indent=2) + "\n"


def budget(author: object = 500, **change: object) -> str:
    return json.dumps({"schema_version": 1, "counter": "callgrind-ir", "tolerance_pct": 1.0,
                       "toolchain": {"python": "p", "valgrind": "v", "libc": "l"},
                       "workloads": {"author-stats": author, "reauthor-mapping": 400}, **change}, indent=2) + "\n"


class RatchetPush(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "bin").mkdir()
        for name in ("gh", "ssh-agent", "ssh-add"):
            stub = self.root / "bin" / name
            stub.write_text(f"#!{sys.executable}\n{STUB}", encoding="utf-8")
            stub.chmod(0o755)
        (self.root / "gitconfig").write_text("", encoding="utf-8")
        self.remote = self.root / "remote.git"
        self.env = dict(os.environ, PATH=f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                        STUB_LOG=str(self.root / "calls.log"), GITHUB_STEP_SUMMARY=str(self.root / "summary"),
                        GITHUB_OUTPUT=str(self.root / "output"), GIT_CONFIG_GLOBAL=str(self.root / "gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{self.remote}.insteadOf",
                        GIT_CONFIG_VALUE_0="git@github.com:owner/repo.git",
                        GIT_COAUTHORSHIP_REPO="owner/repo", GIT_COAUTHORSHIP_RUN_ID="7",
                        GIT_COAUTHORSHIP_LEGS="coverage", GIT_COAUTHORSHIP_DEPLOY_KEY="key material",
                        GIT_COAUTHORSHIP_HEAD_REPO="owner/repo")
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote))
        self.work = self.root / "clone"
        self.git("clone", "-q", str(self.remote), str(self.work))
        self.base = self.commit({RECORD: document(80.0, 81.5), PERF: budget(), "tool.py": "x = 1\n"})
        self.env["GIT_COAUTHORSHIP_HEAD_SHA"] = self.base
        self.stage(document(83.7, 85.2), self.base)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        identity = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
                    for field, value in (("NAME", "Dev"), ("EMAIL", "dev@example.invalid"))}
        return subprocess.run(["git", *args], cwd=cwd, env={**self.env, **identity}, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text, encoding="utf-8")
            self.git("add", name, cwd=self.work)
        self.git("commit", "-q", "-m", "change", cwd=self.work)
        self.git("push", "-q", "origin", "HEAD:main", cwd=self.work)
        return self.git("rev-parse", "HEAD", cwd=self.work)

    def stage(self, text: str, base: str, extra: str = "", leg: str = "coverage") -> None:
        record = PERF if leg == "perf" else RECORD
        leg = self.root / "temp" / "ratchet-data" / leg
        leg.mkdir(parents=True, exist_ok=True)
        (leg / Path(record).name).write_text(text, encoding="utf-8")
        (leg / "base.txt").write_text(base + "\n", encoding="utf-8")
        if extra:
            (leg / extra).write_text("", encoding="utf-8")

    def run_step(self, name: str, fresh: bool = True, **environ: str) -> subprocess.CompletedProcess[str]:
        for made in ("ratchet-work", "ratchet-repo") if fresh else ():
            shutil.rmtree(self.root / "temp" / made, ignore_errors=True)
        script = self.root / "step.sh"
        script.write_text(publish.step_run(WORKFLOW, name), encoding="utf-8")
        return subprocess.run(["bash", "-e", str(script)], cwd=self.root,
                              env={**self.env, "RUNNER_TEMP": str(self.root / "temp"), **environ},
                              capture_output=True, text=True, check=False)

    def main_tip(self) -> str:
        return self.git("--git-dir", str(self.remote), "rev-parse", "refs/heads/main")

    def assert_refused(self, done: subprocess.CompletedProcess[str], reason: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(reason, done.stderr)
        self.assertEqual(self.main_tip(), self.base)

    def test_a_failed_listing_fails_and_selects_nothing(self) -> None:
        done = self.run_step(LIST, STUB_NAMES="ratchet-coverage", STUB_FAIL="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.root / "output").exists())

    def test_a_budget_off_the_schema_or_above_mains_is_refused(self) -> None:
        workloads = {"author-stats": 450, "reauthor-mapping": 400}
        for text in ("{", "[]", budget(501), budget(450.0), budget(0), budget(True), budget(450, tolerance_pct=2.0),
                     budget(450, toolchain={"python": "q", "valgrind": "v", "libc": "l"}), budget(450, counter="ir"),
                     budget(450, schema_version=2), budget(450, workloads={**workloads, "extra": 1}),
                     budget(450, workloads={"author-stats": 450}), budget(450, extra=1)):
            with self.subTest(text=text):
                self.stage(text, self.base, leg="perf")
                self.assert_refused(self.run_step(PUSH, GIT_COAUTHORSHIP_LEGS="perf"), f"{PERF}: refusing")

    def test_an_empty_deploy_key_fails_closed(self) -> None:
        done = self.run_step(PUSH, GIT_COAUTHORSHIP_DEPLOY_KEY="")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("missing its secret", done.stderr)
        self.assertFalse((self.root / "calls.log").exists())


def conjuncts(condition: str | None) -> set[str]:
    return {part.strip() for part in (condition or "").removeprefix("${{").removesuffix("}}").split("&&")}


class Conditions(unittest.TestCase):
    def test_the_push_job_follows_only_a_green_push_run_on_main(self) -> None:
        self.assertEqual(conjuncts(release.jobs("ratchet-push.yml")["push"]["if"]), {
            "github.event.workflow_run.event == 'push'", "github.event.workflow_run.head_branch == 'main'",
            "github.event.workflow_run.head_repository.full_name == github.repository",
            "github.event.workflow_run.conclusion == 'success'"})


if __name__ == "__main__":
    unittest.main()
