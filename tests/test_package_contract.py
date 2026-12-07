"""Tests for the wheel's import and console-script contract.

The two tools are loaded by path in their behavior suites, so those suites
would not catch a broken package name, a typo in a console-script target, or a
missing module in the wheel.  These checks exercise the package as an
installed-style module from outside the checkout instead.
"""
import os
import re
import subprocess
import sys
import tokenize
import tomllib
from pathlib import Path

import _util

ROOT = Path(_util.SCRIPTS).parent
PACKAGE = "git_coauthorship"
VERSIONS = {"reauthor": "1.2.0", "author_stats": "1.1.0"}
MODULES = tuple(VERSIONS)
with open(ROOT / "pyproject.toml", "rb") as _fh:
    PYPROJECT = tomllib.load(_fh)


def test_every_module_is_importable_by_name_and_reports_its_own_version(tmp):
    """Run as a package module from a cwd that is not the checkout."""
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    for name, version in VERSIONS.items():
        result = subprocess.run([sys.executable, "-m", f"{PACKAGE}.{name}", "--version"], cwd=tmp,
                                capture_output=True, text=True, env=env, check=False, timeout=120)
        output = (result.stdout + result.stderr).strip()
        assert (result.returncode, output) == (0, f"{name} {version}"), output


def test_every_module_has_a_main_the_entry_point_can_call(tmp):
    for name in MODULES:
        mod = _util.load(_util.script(f"{name}.py"), f"contract_{name}")
        main = getattr(mod, "main", None)
        assert callable(main), f"{name} has no callable main()"
        # setuptools console scripts call it with no arguments.
        params = main.__code__.co_argcount - len(main.__defaults__ or ())
        assert params == 0, f"{name}.main requires {params} positional argument(s)"


def test_declared_console_scripts_resolve(tmp):
    """A typo here ships a wheel whose commands do not exist."""
    scripts = PYPROJECT["project"]["scripts"]
    assert scripts == {
        "reauthor": "git_coauthorship.reauthor:main",
        "author-stats": "git_coauthorship.author_stats:main",
    }
    for command, target in scripts.items():
        module, _, func = target.partition(":")
        path = ROOT / (module.replace(".", os.sep) + ".py")
        assert path.is_file(), f"{command} points at missing module {module}"
        mod = _util.load(str(path), f"entry_{command.replace('-', '_')}")
        assert callable(getattr(mod, func, None)), (
            f"{command} points at {target}, which is not callable")


def test_the_distribution_version_is_the_one_setuptools_reads(tmp):
    attr = PYPROJECT["tool"]["setuptools"]["dynamic"]["version"]["attr"]
    assert attr == f"{PACKAGE}.__version__", attr
    init = (ROOT / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'^__version__\s*=\s*"(\d+\.\d+\.\d+)"', init,
                      re.MULTILINE)
    assert found, f"no SemVer __version__ in {PACKAGE}/__init__.py"


def _requires_python_floor():
    """`requires-python` as a (major, minor) tuple, from pyproject itself."""
    spec = PYPROJECT["project"]["requires-python"]
    found = re.search(r">=\s*(\d+)\.(\d+)", spec)
    assert found, f"cannot read a floor out of requires-python = {spec!r}"
    return (int(found.group(1)), int(found.group(2)))


def _pep701_uses(path):
    """Return PEP 701 f-string constructs in `path` as (line, what) pairs."""
    found = []
    if not hasattr(tokenize, "FSTRING_START"):
        return found          # 3.11: the file would not have parsed at all
    with open(path, "rb") as fh:
        toks = list(tokenize.tokenize(fh.readline))
    depth = 0
    opened_at = quote = None
    for tok in toks:
        if tok.type == tokenize.FSTRING_START:
            if depth == 0:
                opened_at, quote = tok.start[0], tok.string.lstrip("fFrRbB")
            depth += 1
            continue
        if tok.type == tokenize.FSTRING_END:
            depth -= 1
            if depth == 0:
                opened_at = quote = None
            continue
        if depth and quote and len(quote) < 3:
            if tok.start[0] != opened_at and tok.type != tokenize.NL:
                found.append((opened_at, "newline inside the replacement field"))
            if tok.type == tokenize.STRING and tok.string.startswith(quote[0]):
                found.append((opened_at, "the f-string quote reused inside it"))
    return sorted(set(found))


def test_no_module_uses_syntax_the_oldest_supported_python_cannot_parse(tmp):
    floor = _requires_python_floor()
    if floor >= (3, 12):
        _util.skip(f"requires-python is already {floor[0]}.{floor[1]}")
    problems = []
    for path in sorted(Path(_util.SCRIPTS).glob("*.py")):
        for line, what in _pep701_uses(path):
            problems.append(f"{path.name}:{line}: {what}")
    assert not problems, (
        f"PEP 701 syntax, a SyntaxError on {floor[0]}.{floor[1]}: "
        + "; ".join(problems))


def test_the_package_ships_every_tool(tmp):
    assert PYPROJECT["tool"]["setuptools"]["packages"] == [PACKAGE]
    for name in MODULES:
        assert (ROOT / PACKAGE / f"{name}.py").is_file(), name


def test_a_tool_loaded_by_path_leaves_sys_path_and_sys_modules_as_it_found_them(tmp):
    """Loaded by path, a tool puts its directory on sys.path and imports its
    siblings top-level; every suite shares one process, so each load undoes
    both, failing or not, and gets siblings of its own."""
    first = _util.load(_util.script("reauthor.py"))  # imports what it needs from the stdlib
    before = list(sys.path), set(sys.modules)
    second = _util.load(_util.script("reauthor.py"))
    assert (list(sys.path), set(sys.modules)) == before and second.with_trailer is not first.with_trailer
    assert second.with_trailer("one\n", "", "Key: v") == "one\n\nKey: v\n"
    Path(tmp, "sibling.py").write_text("", encoding="utf-8")
    Path(tmp, "broken.py").write_text("import os, sys\nsys.path.insert(0, os.path.dirname(__file__))\n"
                                      "import sibling\nraise ValueError\n", encoding="utf-8")
    try:
        _util.load(os.path.join(tmp, "broken.py"))
    except ValueError:
        assert (list(sys.path), set(sys.modules)) == before
        return
    raise AssertionError("broken.py loaded")
