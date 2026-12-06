"""A reader for the YAML subset these workflows use, for the suites that hold a
gate list to the workflow files; any other shape refuses, since a guessed
shape is a smaller, green set."""

import re


class WorkflowError(Exception):
    """A workflow shape this parser does not model."""


MAPPING = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_.-]*):(?:[ \t]+(?P<value>.*))?$")
SEQUENCE = re.compile(r"^- (?P<rest>.+)$")
BLOCK_SCALAR = re.compile(r"^[|>][0-9+-]*$")

Step = dict[str, str | None]


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def skippable(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def block_end(lines: list[str], start: int, indent: int) -> int:
    index = start + 1
    while index < len(lines):
        line = lines[index]
        if not skippable(line) and indent_of(line) <= indent:
            break
        index += 1
    return index


def block_scalar(lines: list[str], start: int, key_indent: int,
                 limit: int) -> tuple[str, int]:
    body = []
    index = start + 1
    while index < limit:
        line = lines[index]
        if line.strip() and indent_of(line) <= key_indent:
            break
        body.append(line)
        index += 1
    leads = [indent_of(line) for line in body if line.strip()]
    lead = min(leads) if leads else key_indent + 2
    return "\n".join(line[lead:] if len(line) > lead else "" for line in body), index


def top_level_keys(lines: list[str], key: str) -> list[tuple[int, re.Match[str]]]:
    found = []
    for index, line in enumerate(lines):
        if skippable(line) or indent_of(line) != 0:
            continue
        match = MAPPING.match(line)
        if match is not None and match["key"] == key:
            found.append((index, match))
    return found


def workflow_steps(text: str, workflow: str) -> dict[str, list[Step]]:
    lines = text.splitlines()
    job_matches = top_level_keys(lines, "jobs")
    if len(job_matches) != 1:
        raise WorkflowError(
            f"{workflow} has {len(job_matches)} top-level `jobs:` mappings; this "
            f"reader models exactly one, so which jobs it defines cannot be "
            f"established")
    if top_level_keys(lines, "defaults"):
        raise WorkflowError(
            f"{workflow} sets top-level `defaults:`, which moves where steps run; "
            f"this reader models only a step's own `working-directory:`")
    if job_matches[0][1]["value"] is not None:
        raise WorkflowError(
            f"{workflow} writes `jobs:` as a flow mapping; this reader models "
            f"only the block form")

    jobs: dict[str, tuple[int, int]] = {}
    index = job_matches[0][0] + 1
    while index < len(lines):
        line = lines[index]
        if skippable(line):
            index += 1
            continue
        if indent_of(line) < 2:
            break
        if indent_of(line) != 2:
            raise WorkflowError(
                f"{workflow}: expected a job entry under `jobs:`, found {line!r}")
        match = MAPPING.match(line.strip())
        if not match or match["value"] is not None:
            raise WorkflowError(f"{workflow}: expected a job entry, found {line!r}")
        name = match["key"]
        if name in jobs:
            raise WorkflowError(f"{workflow}: duplicate job {name!r}")
        jobs[name] = (index + 1, block_end(lines, index, 2))
        index = jobs[name][1]

    return {name: job_steps(lines, name, span, workflow)
            for name, span in jobs.items()}


def job_steps(lines: list[str], name: str, span: tuple[int, int],
              workflow: str) -> list[Step]:
    start, end = span
    steps: list[Step] = []
    index = start
    while index < end:
        line = lines[index]
        if skippable(line):
            index += 1
            continue
        if indent_of(line) != 4:
            raise WorkflowError(
                f"{workflow}: expected a step list or a job key in job "
                f"`{name}`, found {line!r}")
        match = MAPPING.match(line.strip())
        if not match:
            raise WorkflowError(
                f"{workflow}: expected a job key in job `{name}`, found {line!r}")
        if match["key"] == "defaults":
            raise WorkflowError(
                f"{workflow}: job `{name}` sets `defaults:`, which moves where its "
                f"steps run; this reader models only a step's own `working-directory:`")
        if match["key"] == "steps" and match["value"] is not None:
            raise WorkflowError(
                f"{workflow}: `steps:` carries a value in job `{name}`; this "
                f"reader models only the block form")
        if match["key"] != "steps":
            # The whole block, so `permissions:`'s children are not read as steps.
            index = block_end(lines, index, 4)
            continue
        index = step_entries(lines, name, index + 1, block_end(lines, index, 4),
                             workflow, steps)
    return steps


def step_entries(lines: list[str], name: str, start: int, end: int,
                 workflow: str, steps: list[Step]) -> int:
    index = start
    while index < end:
        line = lines[index]
        if skippable(line):
            index += 1
            continue
        entry = SEQUENCE.match(line.strip()) if indent_of(line) == 6 else None
        if entry is None:
            raise WorkflowError(
                f"{workflow}: expected a step entry in job `{name}`, found {line!r}")
        stop = block_end(lines, index, 6)
        steps.append(step_fields(lines, name, index + 1, stop, workflow,
                                 entry["rest"]))
        index = stop
    return index


def apply_field(lines: list[str], end: int, key: str, value: str, at: int,
                step: Step, workflow: str) -> int:
    if key == "run":
        if not value or BLOCK_SCALAR.match(value):
            step["run"], after = block_scalar(lines, at, 8, end)
            return after
        step["run"] = value
    elif key == "uses":
        step["uses"] = value.split()[0] if value else None
    elif key == "with":
        if value:
            raise WorkflowError(
                f"{workflow}: `with: {value}` is a flow mapping; this reader models "
                f"only the block form, whose values may name files")
        after = block_end(lines, at, 8)
        # Values only: an input's name is not a path, its value may be.
        step["with"] = "\n".join(
            ((match["value"] or "") if (match := MAPPING.match(line.strip())) else "")
            if indent_of(line) == 10 else line for line in lines[at + 1:after])
        return after
    elif key == "working-directory":
        if not value or BLOCK_SCALAR.match(value) or "${{" in value:
            raise WorkflowError(
                f"{workflow}: `working-directory: {value}` is not a literal path, "
                f"so where the step's paths resolve cannot be established")
        step["dir"] = value
    elif not value or BLOCK_SCALAR.match(value):
        # A `with:`/`env:` block is a step's input, not a file it reads.
        return block_end(lines, at, 8)
    return at + 1


def step_fields(lines: list[str], name: str, start: int, end: int,
                workflow: str, dash: str) -> Step:
    # `dash`, the text after the step's `- `, is its first key.
    step: Step = {"run": None, "uses": None, "dir": None, "with": None}
    index = start
    if dash:
        match = MAPPING.match(dash)
        if not match:
            raise WorkflowError(
                f"{workflow}: expected a key on the step entry in job `{name}`, "
                f"found {dash!r}")
        index = apply_field(lines, end, match["key"],
                            (match["value"] or "").strip(), start - 1, step, workflow)
    while index < end:
        line = lines[index]
        if skippable(line):
            index += 1
            continue
        match = MAPPING.match(line.strip()) if indent_of(line) == 8 else None
        if not match:
            raise WorkflowError(
                f"{workflow}: expected a key in a step of job `{name}`, found {line!r}")
        index = apply_field(lines, end, match["key"],
                            (match["value"] or "").strip(), index, step, workflow)
    return step


# `${{ }}` is expanded before bash sees it, so its text is not a path.
EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
CANDIDATE = re.compile(r"[A-Za-z0-9._/-]+")


def candidates(text: str) -> list[str]:
    return CANDIDATE.findall(EXPRESSION.sub(" ", text))


def resolve(candidate: str, files: tuple[str, ...]) -> tuple[str, ...]:
    candidate = candidate[2:] if candidate.startswith("./") else candidate
    candidate = candidate.rstrip("/")
    if not candidate:
        return ()
    if candidate in files:
        return (candidate,)
    prefix = candidate + "/"
    return tuple(f for f in files if f.startswith(prefix))
