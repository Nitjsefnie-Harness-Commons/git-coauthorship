"""Hold Dependabot's directories out of `.github/`: GitHub refuses a pull request
that changes files there for every ecosystem but github-actions (HTTP 400,
dependabot-core#15237), so a docker entry under it never opens its digest
update. The reader models only the shapes dependabot.yml uses today and
refuses any other, since a guessed shape is a smaller, green set."""
import importlib.util
import posixpath
import re
import shlex
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEPENDABOT = HERE.parent / "dependabot.yml"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lists = load("test_gate_list")
yml = lists.yml
WorkflowError = lists.WorkflowError

GLOB = re.compile(r"[*?\[\]{}]")


def normalise(directory: str) -> str:
    """Dependabot strips leading slashes and resolves `.` and `..`."""
    return posixpath.normpath("/" + directory.lstrip("/"))


def updates(text: str) -> list[tuple[str, list[str]]]:
    """Each `updates:` entry's ecosystem and the directories it names, as written."""
    lines = text.splitlines()
    top = lists.children(lines, 0, len(lines), 0)
    if set(top) != {"version", "updates"} or lists.scalar(top["version"][0] or "") != "2":
        raise WorkflowError(f"expected `version: 2` and `updates:`, found {sorted(top)}")
    value, start, end = top["updates"]
    if value is not None:
        raise WorkflowError(f"`updates: {value}` is not a block list")
    found = []
    index = start
    while index < end:
        line = lines[index]
        if yml.skippable(line):
            index += 1
            continue
        item = yml.SEQUENCE.match(line.strip()) if yml.indent_of(line) == 2 else None
        if item is None:
            raise WorkflowError(f"expected an update entry, found {line!r}")
        stop = yml.block_end(lines, index, 2)
        body = [" " * 4 + item["rest"]] + lines[index + 1:stop]
        # Nested keys (schedule, groups, ignore) sit deeper and are skipped whole.
        keys = lists.children(body, 0, len(body), 4)
        if "package-ecosystem" not in keys:
            raise WorkflowError(f"an update entry names no package-ecosystem: {body[0]!r}")
        ecosystem = lists.scalar(keys["package-ecosystem"][0] or "")
        named = [lists.scalar(keys["directory"][0] or "")] if "directory" in keys else []
        if "directories" in keys:
            named += lists.strings(body, keys["directories"], 6)
        if not named or not all(named):
            raise WorkflowError(f"the {ecosystem} entry names no directory")
        for directory in named:
            if GLOB.search(directory):
                raise WorkflowError(f"{directory!r} is a glob, whose matches are not read here")
        found.append((ecosystem, named))
        index = stop
    return found


def under_github(text: str) -> list[tuple[str, str]]:
    """The (ecosystem, directory) pairs, github-actions aside, that resolve under `.github`."""
    return [(ecosystem, directory) for ecosystem, named in updates(text)
            if ecosystem != "github-actions" for directory in named
            if normalise(directory).split("/")[1].casefold() == ".github"]


def build_context(workflow: str) -> str:
    """The directory the perf job's single `docker build` reads its Dockerfile from."""
    builds = [shlex.split(line) for step in yml.workflow_steps(workflow, "tests.yml")["perf"]
              for line in (step["run"] or "").splitlines() if line.startswith("docker build ")]
    if len(builds) != 1 or any(word in ("-f", "--file") or word.startswith("--file=") for word in builds[0]):
        raise WorkflowError(f"expected one `docker build` without --file, found {builds}")
    return builds[0][-1]


PIP = "  - package-ecosystem: pip\n    directory: \"/\"\n"


def entry(ecosystem: str, directory: str) -> str:
    return f"version: 2\nupdates:\n  - package-ecosystem: {ecosystem}\n    directory: {directory}\n"


class Invariant(unittest.TestCase):
    def test_only_github_actions_names_a_directory_under_dot_github(self) -> None:
        text = DEPENDABOT.read_text(encoding="utf-8")
        self.assertTrue(any(ecosystem != "github-actions" for ecosystem, _ in updates(text)))
        self.assertEqual(under_github(text), [])

    def test_the_docker_entry_holds_the_dockerfile_the_perf_job_builds(self) -> None:
        workflow = lists.read("tests.yml")
        context = normalise(build_context(workflow))
        docker = [normalise(directory) for ecosystem, named in updates(DEPENDABOT.read_text(encoding="utf-8"))
                  if ecosystem == "docker" for directory in named]
        self.assertIn(context, docker)
        dockerfile = context.lstrip("/") + "/Dockerfile"
        # Deny-by-default .gitignore: a Dockerfile on disk but unnamed is not in the checkout.
        tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--error-unmatch", "--", dockerfile],
                                 capture_output=True, text=True, check=False)
        self.assertEqual(tracked.returncode, 0, tracked.stderr)
        # The step that reads the pinned digest names the same file the build does.
        self.assertTrue(any(dockerfile in (step["run"] or "") for step in yml.workflow_steps(workflow, "tests.yml")["perf"]))


class Reader(unittest.TestCase):
    def test_every_spelling_that_resolves_under_dot_github_is_found(self) -> None:
        for directory in ('"/.github/perf"', '".github/perf"', '"./.github/x"', '"/./.github/x"',
                          '"/.github/../.github/x"', '"//.github/x"', '"/docker/../.github/x"',
                          '"/.github"', "/.github/x", "'/.github/x'", '"/.GitHub/x"', '"/../.github/x"'):
            with self.subTest(directory=directory):
                self.assertEqual(len(under_github(entry("docker", directory))), 1)

    def test_a_near_miss_is_not_under_dot_github(self) -> None:
        for directory in ('"/"', '"/docker/perf"', '"/.githubx/y"', '"/.github-x"', '"/docker/.github/y"',
                          '"/.github/../docker"', '"./docker"', '"/x/../docker/perf"'):
            with self.subTest(directory=directory):
                self.assertEqual(under_github(entry("docker", directory)), [])

    def test_github_actions_alone_may_name_a_directory_under_dot_github(self) -> None:
        self.assertEqual(under_github(entry("github-actions", '"/.github/workflows"')), [])
        self.assertEqual(under_github(entry("pip", '"/.github/workflows"')), [("pip", "/.github/workflows")])

    def test_directories_are_read_in_both_list_forms_beside_directory(self) -> None:
        flow = ("version: 2\nupdates:\n  - package-ecosystem: docker\n"
                "    directories: [\"/docker/a\", '/.github/b']\n")
        block = ("version: 2\nupdates:\n  - package-ecosystem: docker\n    directory: /docker/a\n"
                 "    directories:\n      - \"/docker/b\"\n      - /.github/c # why\n")
        self.assertEqual(under_github(flow), [("docker", "/.github/b")])
        self.assertEqual(updates(block), [("docker", ["/docker/a", "/docker/b", "/.github/c"])])
        self.assertEqual(under_github(block), [("docker", "/.github/c")])

    def test_the_shapes_dependabot_yml_uses_are_read(self) -> None:
        text = ("# a comment\n\nversion: 2\nupdates:\n  # a note\n" + PIP +
                "    schedule:\n      interval: weekly\n    groups:\n      pip:\n        patterns:\n"
                "          - \"*\"\n    ignore:\n      - dependency-name: x\n"
                "        update-types: [\"version-update:semver-major\", \"version-update:semver-minor\"]\n"
                "      - dependency-name: y\n        directory: /.github/nested\n"
                "\n  # next\n  - package-ecosystem: docker\n    directory: \"/docker/perf\" # the image\n"
                "    schedule:\n      interval: weekly\n")
        self.assertEqual(updates(text), [("pip", ["/"]), ("docker", ["/docker/perf"])])

    def test_shapes_it_cannot_read_are_refused(self) -> None:
        head = "version: 2\nupdates:\n"
        cases = {
            "no updates": "version: 2\n",
            "another top-level key": head + PIP + "registries: {}\n",
            "another version": "version: 3\nupdates:\n" + PIP,
            "flow updates": "version: 2\nupdates: [{package-ecosystem: pip}]\n",
            "entry without a directory": head + "  - package-ecosystem: pip\n    schedule:\n      interval: daily\n",
            "empty directory": head + "  - package-ecosystem: pip\n    directory: \"\"\n",
            "block directory value": head + "  - package-ecosystem: pip\n    directory:\n      /x\n",
            "empty directories": head + "  - package-ecosystem: pip\n    directories: []\n",
            "directories scalar": head + "  - package-ecosystem: pip\n    directories: /x\n",
            "list at the key's own indent": head + "  - package-ecosystem: pip\n    directories:\n    - /x\n",
            "glob directory": head + "  - package-ecosystem: pip\n    directory: \"/*\"\n",
            "glob in directories": head + "  - package-ecosystem: pip\n    directories: [\"/**\"]\n",
            "anchored value": head + "  - package-ecosystem: pip\n    directory: &d /x\n",
            "entry without an ecosystem": head + "  - directory: /x\n",
            "duplicate key": head + PIP + "    directory: /y\n",
            "entry at the wrong indent": head + "   - package-ecosystem: pip\n    directory: /x\n",
            "entry that is not a list item": head + "  package-ecosystem: pip\n",
            "key at the wrong indent": head + "  - package-ecosystem: pip\n     directory: /x\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                with self.assertRaises(WorkflowError):
                    updates(text)

    def test_the_perf_jobs_docker_build_is_read_and_a_shape_that_hides_the_context_is_refused(self) -> None:
        job = "jobs:\n  perf:\n    steps:\n      - name: build\n        run: |\n"
        self.assertEqual(build_context(job + "          docker build --tag t docker/perf\n"), "docker/perf")
        for name, run in {"none": "          echo hi\n",
                          "twice": "          docker build a\n          docker build b\n",
                          "--file": "          docker build --file other.Dockerfile --tag t docker/perf\n",
                          "-f": "          docker build -f other --tag t docker/perf\n",
                          "--file=": "          docker build --file=other --tag t docker/perf\n"}.items():
            with self.subTest(name), self.assertRaises(WorkflowError):
                build_context(job + run)


if __name__ == "__main__":
    unittest.main()
