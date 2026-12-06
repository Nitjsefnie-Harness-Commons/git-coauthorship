"""Pin the workflow reader the gate-list suites share: what it reads verbatim
and every shape it refuses."""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

spec = importlib.util.spec_from_file_location("workflow_reader", HERE / "workflow_reader.py")
assert spec is not None and spec.loader is not None
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class Parser(unittest.TestCase):
    def steps(self, text: str) -> list[dict[str, str | None]]:
        return reader.workflow_steps(text, "w.yml")["actionlint"]

    def test_block_scalar_run_text_is_read_verbatim(self) -> None:
        text = ("name: w\njobs:\n  actionlint:\n    # a comment\n\n    steps:\n"
                "      - name: a step\n        run: |\n          echo one\n"
                "          # a comment bash receives\n          grep README.md\n"
                "        if: ${{ !cancelled() }}\npermissions:\n  contents: read\n")
        self.assertEqual(self.steps(text), [{"run": "echo one\n# a comment bash receives\n"
                                             "grep README.md", "uses": None, "dir": None,
                                             "with": None}])

    def test_the_shapes_this_repositorys_workflows_use(self) -> None:
        text = ("name: w\njobs:\n  actionlint:\n    name: lint (${{ matrix.os }})\n"
                "    strategy:\n      matrix:\n        os: [a, b]\n"
                "    runs-on: ${{ matrix.os }}\n    env:\n      A: b\n    permissions:\n"
                "      contents: read\n    steps:\n"
                "      - uses: owner/action@ref # v1\n"
                "        with:\n          fetch-depth: 0\n"
                "          cache-dependency-path: requirements-*.txt\n"
                "      - name: s\n        env:\n          X: ${{ github.sha }}\n"
                "        working-directory: dist\n        run: python run_tests.py\n")
        self.assertEqual(self.steps(text), [
            {"run": None, "uses": "owner/action@ref", "dir": None,
             "with": "0\nrequirements-*.txt"},
            {"run": "python run_tests.py", "uses": None, "dir": "dist", "with": None}])

    def test_refuses_shapes_it_cannot_read(self) -> None:
        head = "name: w\njobs:\n  actionlint:\n"
        cases = {
            "flow jobs": "name: w\njobs: {actionlint: {runs-on: x}}\n",
            "two jobs keys": head + "    steps: []\njobs:\n",
            "duplicate job": head + "    runs-on: x\n  actionlint:\n    runs-on: x\n",
            "flow steps": head + "    steps: [{run: cat README.md}]\n",
            "job at the wrong indent": "name: w\njobs:\n   actionlint:\n",
            "job with an inline value": "name: w\njobs:\n  actionlint: {runs-on: x}\n",
            "job key at the wrong indent": head + "   runs-on: x\n",
            "job key that is no key": head + "    [1, 2]\n",
            "step without a dash": head + "    steps:\n        run: echo\n",
            "dash with no key": head + "    steps:\n      - 123\n",
            "step key at the wrong indent": head + "    steps:\n      - run: echo\n         x: 1\n",
            "step key that is no key": head + "    steps:\n      - run: echo\n        [1, 2]\n",
        }
        for why, text in cases.items():
            with self.subTest(why), self.assertRaises(reader.WorkflowError):
                reader.workflow_steps(text, "w.yml")

    def test_resolve_and_candidates(self) -> None:
        files = ("action.yml", ".github/workflows/tests.yml", ".github/workflows/a.yml")
        self.assertEqual(reader.resolve("action.yml", files), ("action.yml",))
        self.assertEqual(reader.resolve("./action.yml", files), ("action.yml",))
        self.assertEqual(reader.resolve("action.yml/", files), ("action.yml",))
        self.assertEqual(reader.resolve(".github/workflows", files), files[1:])
        self.assertEqual(reader.resolve("absent.yml", files), ())
        self.assertEqual(reader.resolve(".", files), ())
        self.assertEqual(reader.candidates("cat ${{ matrix.python }}/x.yml"), ["cat", "/x.yml"])


class ThisRepository(unittest.TestCase):
    def test_every_tracked_workflow_parses(self) -> None:
        for path in sorted((HERE.parent / "workflows").glob("*.yml")):
            self.assertTrue(reader.workflow_steps(path.read_text(encoding="utf-8"), path.name), path.name)


if __name__ == "__main__":
    unittest.main()
