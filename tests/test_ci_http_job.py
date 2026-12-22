"""The catalog-http-e2e job builds and runs catalog-provided Dockerfiles and servers.

Its checkout must not leave the workflow token in .git/config. This test reads the
workflow as text (standard library only), so it runs even where PyYAML is not installed.
"""
import pathlib
import re

CI = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "ci.yml"


def _job(name):
    text = CI.read_text()
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.S | re.M)
    assert m, f"job {name} not found in ci.yml"
    return m.group(1)


def _checkout_blocks(job):
    """Each `actions/checkout` step as text, up to the next step."""
    return re.findall(r"^      - uses: actions/checkout@[^\n]*\n(?:        [^\n]*\n)*", job, re.M)


def test_http_e2e_checkout_does_not_persist_credentials():
    blocks = _checkout_blocks(_job("catalog-http-e2e"))
    assert len(blocks) == 1
    assert re.search(r"^        with:\n          persist-credentials: false$", blocks[0], re.M), blocks[0]


def test_the_check_detects_a_checkout_that_persists_credentials():
    bad = "    steps:\n      - uses: actions/checkout@v4\n      - uses: actions/setup-python@v5\n"
    assert not re.search(r"persist-credentials: false", _checkout_blocks(bad)[0])
    worse = "      - uses: actions/checkout@v4\n        with:\n          persist-credentials: true\n"
    assert not re.search(r"persist-credentials: false", _checkout_blocks(worse)[0])
