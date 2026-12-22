import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from toolset.benchmark.test_types import http_type

ROOT = pathlib.Path(__file__).resolve().parent.parent
VECTORS = json.loads((ROOT / "tests" / "fixtures" / "http_vectors.json").read_text())["cases"]
BASE = "http://127.0.0.1:1"


def _fetcher(responses):
    queue = list(responses)

    def fetch(url, accept="json"):
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        return http_type.Response(
            item.get("status"), {k.lower(): v for k, v in item.get("headers", {}).items()},
            item["body"].encode() if "body" in item else None, item.get("error"))
    return fetch


def _level(findings):
    levels = {f.level for f in findings}
    return "fail" if "fail" in levels else "warn" if "warn" in levels else "pass"


@pytest.mark.parametrize("case", VECTORS, ids=[c["name"] for c in VECTORS])
def test_vector(case):
    test = {http_type.ENDPOINTS[case["endpoint"]].url_key: case["route"]}
    outcome = http_type.verify_cell(
        case["endpoint"], BASE, test, _fetcher(case["responses"]), date_delay=0)
    assert _level(outcome.findings) == case["expected"]
    assert outcome.status == (http_type.FAILED if case["expected"] == "fail" else http_type.VERIFIED)
    if "contains" in case:
        assert any(case["contains"] in f.message for f in outcome.findings)


def test_vectors_cover_every_level_and_both_endpoints():
    assert {c["expected"] for c in VECTORS} == {"pass", "warn", "fail"}
    assert {c["endpoint"] for c in VECTORS} == {"json", "plaintext"}


def test_endpoint_table_matches_spec():
    table = {n: (e.url_key, e.stage) for n, e in http_type.ENDPOINTS.items()}
    assert table == {
        "json": ("json_url", "A"), "plaintext": ("plaintext_url", "A"),
        "db": ("db_url", "B"), "query": ("query_url", "B"), "fortune": ("fortune_url", "B"),
        "update": ("update_url", "B"), "cached-query": ("cached_query_url", "C")}
    assert http_type.VERIFIED_STAGES == ("A",)


@pytest.mark.parametrize("endpoint,reason", [
    ("db", "stage B: declared, not verified"), ("query", "stage B"), ("fortune", "stage B"),
    ("update", "stage B"), ("cached-query", "stage C: declared, not verified"),
    ("grpc", "unknown endpoint"),
])
def test_unverified_endpoints_are_unsupported_and_never_fetch(endpoint, reason):
    def boom(*a, **k):
        raise AssertionError("must not fetch")
    out = http_type.verify_cell(endpoint, BASE, {"db_url": "/db", "query_url": "/q",
                                                 "fortune_url": "/f", "update_url": "/u",
                                                 "cached_query_url": "/c"}, boom)
    assert out.status == http_type.UNSUPPORTED and reason in out.reason
    assert out.markers(endpoint)[0].startswith(f"BENCH_UNSUPPORTED endpoint={endpoint} ")


def test_missing_url_key_is_unsupported():
    out = http_type.verify_cell("json", BASE, {"port": 8080}, None)
    assert out.status == http_type.UNSUPPORTED and "json_url" in out.reason


def test_markers_never_carry_timing():
    ok = http_type.verify_cell("json", BASE, {"json_url": "/json"}, _fetcher(
        [c for c in VECTORS if c["name"] == "json ok"][0]["responses"]), date_delay=0)
    assert ok.markers("json", BASE + "/json") == [f"BENCH_VERIFY_OK endpoint=json url={BASE}/json"]
    bad = http_type.verify_cell("json", BASE, {"json_url": "/json"}, _fetcher(
        [c for c in VECTORS if c["name"] == "json wrong message"][0]["responses"]), date_delay=0)
    [line] = bad.markers("json")
    assert line.startswith("BENCH_VERIFY_FAIL endpoint=json Expected message")
    for text in (line, *ok.markers("json")):
        assert "STARTTIME" not in text and "RESULT_BEGIN" not in text


def test_modules_do_not_import_each_other():
    for name, other in (("http_type", "algorithm_type"), ("algorithm_type", "http_type")):
        source = (ROOT / "toolset" / "benchmark" / "test_types" / f"{name}.py").read_text()
        assert f"import {other}" not in source and f"{other} import" not in source


# --- a real HTTP server on localhost: the default fetch, no Docker ---

class _Handler(BaseHTTPRequestHandler):
    wrong = False
    hits = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).hits += 1
        body, ctype = {
            "/json": (b'{"message": "Hello, World!"}', "application/json"),
            "/plaintext": (b"Hello, World!", "text/plain"),
        }.get(self.path, (b"", "text/plain"))
        if type(self).wrong and self.path == "/json":
            body = b'{"message": "wrong"}'
        self.send_response_only(200)
        self.send_header("Server", "stub")
        self.send_header("Date", f"Sat, 28 Nov 2026 12:00:{type(self).hits % 60:02d} GMT")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    _Handler.wrong, _Handler.hits = False, 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


TEST = {"port": 8080, "json_url": "/json", "plaintext_url": "/plaintext", "db_url": "/db"}


@pytest.mark.parametrize("endpoint", ["json", "plaintext"])
def test_real_server_verifies(server, endpoint):
    out = http_type.verify_cell(endpoint, server, TEST, date_delay=0)
    assert out.status == http_type.VERIFIED and out.findings == []


def test_real_server_wrong_body_fails(server):
    _Handler.wrong = True
    out = http_type.verify_cell("json", server, TEST, date_delay=0)
    assert out.status == http_type.FAILED and "Expected message" in out.reason


def test_connection_refused_is_a_failure_not_an_exception():
    out = http_type.verify_cell("json", "http://127.0.0.1:9", TEST, date_delay=0)
    assert out.status == http_type.FAILED and out.reason.startswith("No response")
