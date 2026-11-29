import pathlib

import pytest

import yaml  # pinned in requirements-dev.txt; a missing PyYAML must fail, not skip the workflow guards

WF = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "benchmark-round.yml"


def _load():
    return yaml.safe_load(WF.read_text())


def test_workflow_suite_input_and_permissions():
    d = _load()
    inputs = d[True]["workflow_dispatch"]["inputs"]
    assert inputs["suite"]["options"] == ["", "smoke", "standard", "stress",
                                          "P", "M", "G", "GG"]
    assert "5" in inputs["content_size"]["options"] and "50" in inputs["content_size"]["options"]
    assert d["permissions"] == {"contents": "read"}


def test_workflow_matrix_from_list_output_and_no_inline_inputs():
    d = _load()
    assert "include" in d["jobs"]["run"]["strategy"]["matrix"]
    text = WF.read_text()
    # inputs reach shell only through env:
    for line in text.splitlines():
        if line.strip().startswith(("run:", "- run:")) or "./ssgberk" in line:
            assert "${{ inputs." not in line and "${{ matrix." not in line


def test_suite_rounds_run_one_suite_cell():
    d = _load()
    run = d["jobs"]["run"]
    step = next(s for s in run["steps"] if s.get("name") == "Run benchmark")
    assert step["env"]["SUITE"] == "${{ matrix.suite }}"
    assert step["env"]["CELL"] == "${{ matrix.cell }}"
    assert '--suite "$SUITE" --cell "$CELL"' in step["run"]
    # ad-hoc dispatch keeps working
    assert '-nf "$NF" -cs "$CS" -mr "$MR"' in step["run"]
    assert run["timeout-minutes"] == "${{ matrix.timeout_minutes }}"


def test_adhoc_matrix_keeps_full_job_timeout():
    step = next(s for s in _load()["jobs"]["list"]["steps"] if s.get("id") == "list")
    assert "timeout_minutes: 360" in step["run"]


def test_result_dir_finds_nested_suite_cell():
    d = _load()
    step = next(s for s in d["jobs"]["run"]["steps"]
                if s.get("name") == "Record runner environment")
    assert "results/*/*/nf*-cs*/" in step["run"]


WORKFLOWS = WF.parent
ACTION = WF.parent.parent / "actions" / "checkout-catalog" / "action.yml"


def test_no_workflow_depends_on_git_submodules():
    root = WF.parent.parent.parent
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text()
        assert "submodules" not in text, path.name
        assert "recurse-submodules" not in text, path.name
    assert not (root / ".gitmodules").exists()


def test_every_toolset_run_uses_the_locked_catalog_checkout():
    for path in WORKFLOWS.glob("*.yml"):
        doc = yaml.safe_load(path.read_text())
        for name, job in doc["jobs"].items():
            steps = job.get("steps", [])
            runs = [s for s in steps if "./ssgberk" in str(s.get("run", ""))]
            if not runs:
                continue
            uses = [i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/checkout-catalog"]
            assert uses, f"{path.name}:{name} runs ./ssgberk without the locked catalog checkout"
            first_run = min(i for i, s in enumerate(steps) if "./ssgberk" in str(s.get("run", "")))
            assert uses[0] < first_run, f"{path.name}:{name} checks the catalog out after running"
            assert steps[uses[0]]["with"]["id"] == "ssg"
            for s in runs:
                for line in s["run"].splitlines():
                    if "./ssgberk" in line:
                        assert "--catalog ssg --catalog-dir .catalogs/ssg" in line, (path.name, name, line)


def test_checkout_action_pins_verifies_and_keeps_no_credentials():
    doc = yaml.safe_load(ACTION.read_text())
    steps = doc["runs"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["ref"] == "${{ steps.lock.outputs.commit }}"
    assert checkout["with"]["path"] == ".catalogs/${{ inputs.id }}"
    verify = steps[-1]["run"]
    assert "catalog_lock.py verify" in verify and "rev-parse HEAD" in verify
    # the id reaches the shell only through env:
    assert all("${{ inputs.id }}" not in str(s.get("run", "")) for s in steps)


def _checkout_steps():
    docs = [(path.name, yaml.safe_load(path.read_text())) for path in WORKFLOWS.glob("*.yml")]
    for name, doc in docs:
        for job, body in doc["jobs"].items():
            for step in body.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    yield f"{name}:{job}", step
    for step in yaml.safe_load(ACTION.read_text())["runs"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            yield "checkout-catalog", step


def test_no_checkout_persists_credentials():
    # the tool checkout is mounted into the toolset container, and catalog code runs
    # next to it: a token left in .git/config would be readable by that code
    seen = list(_checkout_steps())
    assert len(seen) >= 8
    for where, step in seen:
        assert step.get("with", {}).get("persist-credentials") is False, where


def test_workflows_never_hand_the_token_to_catalog_steps():
    for path in list(WORKFLOWS.glob("*.yml")) + [ACTION]:
        text = path.read_text()
        assert "secrets.GITHUB_TOKEN" not in text and "github.token" not in text, path.name
