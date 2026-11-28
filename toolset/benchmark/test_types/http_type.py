"""The `http` test type: endpoint table and stage A verification (spec 011).

The server model: the image's CMD serves HTTP on `port` (spec 010 R-6) and BT
drives it from outside. This module is pure: it takes a `fetch` function and
knows nothing about Docker, so recorded responses can drive it in tests. It
verifies; it never times anything. Load generation and the result JSON belong
to the measurement engine (BT #30, perfratio#240).

It does not import `algorithm_type`, and `algorithm_type` does not import it
(spec 011 R-7).
"""
import json
import re
import time
import urllib.error
import urllib.request
from collections import namedtuple
from dataclasses import dataclass, field

Endpoint = namedtuple('Endpoint', 'name url_key stage')

# Spec 011 R-4. Stage A is verified here; B and C are declared, not verified.
ENDPOINTS = {e.name: e for e in (
    Endpoint('json', 'json_url', 'A'),
    Endpoint('plaintext', 'plaintext_url', 'A'),
    Endpoint('db', 'db_url', 'B'),
    Endpoint('query', 'query_url', 'B'),
    Endpoint('fortune', 'fortune_url', 'B'),
    Endpoint('update', 'update_url', 'B'),
    Endpoint('cached-query', 'cached_query_url', 'C'),
)}
URL_KEYS = tuple(e.url_key for e in ENDPOINTS.values())
VERIFIED_STAGES = ('A',)

VERIFIED = 'verified'
FAILED = 'failed'
UNSUPPORTED = 'unsupported'

MIN_ROUTE = {'json': 5, 'plaintext': 10}
CONTENT_TYPES = {
    'json': re.compile(r'^application/json(; ?charset=(UTF|utf)-8)?$'),
    'plaintext': re.compile(r'^text/plain(; ?charset=(UTF|utf)-8)?$'),
}
ACCEPT = {
    'json': 'application/json,text/html;q=0.9,application/xhtml+xml;q=0.9,'
            'application/xml;q=0.8,*/*;q=0.7',
    'plaintext': 'text/plain,text/html;q=0.9,application/xhtml+xml;q=0.9,'
                 'application/xml;q=0.8,*/*;q=0.7',
}
# IMF-fixdate (RFC 7231 section 7.1.1.1); "UTC" is accepted as the TFB verifier does.
DATE_RE = re.compile(
    r'^(Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} '
    r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} '
    r'\d{2}:\d{2}:\d{2} (GMT|UTC)$')
HELLO = 'hello, world!'


@dataclass
class Response:
    status: int = None
    headers: dict = field(default_factory=dict)  # lower-cased names
    body: bytes = None
    error: str = None

    def header(self, name):
        return self.headers.get(name.lower())


@dataclass
class Finding:
    level: str  # 'warn' or 'fail'
    message: str
    url: str

    def as_dict(self):
        return {'level': self.level, 'message': self.message, 'url': self.url}


@dataclass
class Outcome:
    status: str  # verified, failed or unsupported
    reason: str = None
    findings: list = field(default_factory=list)

    def markers(self, endpoint, url=None):
        """The BENCH_ marker line for this outcome (spec 011 R-6). No timing marker."""
        if self.status == VERIFIED:
            return [f'BENCH_VERIFY_OK endpoint={endpoint} url={url}']
        if self.status == UNSUPPORTED:
            return [f'BENCH_UNSUPPORTED endpoint={endpoint} {self.reason}']
        return [f'BENCH_VERIFY_FAIL endpoint={endpoint} {self.reason}']


def fetch(url, accept='json', timeout=15.0):
    """GET `url`. Never raises: transport errors go to `Response.error`."""
    req = urllib.request.Request(url, headers={'Accept': ACCEPT.get(accept, accept)})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(resp.status, _headers(resp.headers), resp.read())
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp is not None else b''
        return Response(e.code, _headers(e.headers), body)
    except Exception as e:  # refused, reset, timeout, bad status line
        return Response(None, {}, None, f'{type(e).__name__}: {e}')


def _headers(msg):
    out = {}
    for name, value in (msg.items() if msg is not None else []):
        key = name.lower()
        out[key] = value if key not in out else out[key] + ', ' + value
    return out


def _fail(message, url):
    return Finding('fail', message, url)


def _warn(message, url):
    return Finding('warn', message, url)


def _common(kind, route, resp, url):
    if resp.status is None:
        return [_fail(f'No response ({resp.error or "unknown error"})', url)]
    problems = []
    if not resp.body:
        problems.append(_fail('Empty response body', url))
    if len(route) < MIN_ROUTE[kind]:
        problems.append(_fail(
            f"Route for {kind} must be at least {MIN_ROUTE[kind]} characters, found '{route}'", url))
    return problems


def _headers_findings(kind, resp, url, refetch, date_delay):
    out = []
    for name in ('Server', 'Date', 'Content-Type'):
        if resp.header(name) is None:
            out.append(_fail(f'Required response header missing: {name}', url))
    if resp.header('Content-Length') is None and resp.header('Transfer-Encoding') is None:
        out.append(_fail('Required size header missing: include Content-Length '
                         'or Transfer-Encoding', url))
    date = resp.header('Date')
    if date is not None and not DATE_RE.match(date):
        out.append(_warn(f"Date header '{date}' is not an RFC 7231 IMF-fixdate", url))
    if date_delay:
        time.sleep(date_delay)
    if date is not None and refetch().header('Date') == date:
        out.append(_fail(f"Date header is cached: '{date}' on two requests "
                         f'{date_delay:g}s apart', url))
    ctype = resp.header('Content-Type')
    if ctype is not None and not CONTENT_TYPES[kind].match(ctype):
        out.append(_fail(f"Content-Type '{ctype}' does not match "
                         f"'{CONTENT_TYPES[kind].pattern}'", url))
    return out


def _status(resp, url):
    return [] if resp.status == 200 else [_fail(f'HTTP status {resp.status}, expected 200', url)]


def _verify_json(base_url, route, do_fetch, date_delay):
    url = base_url + route
    resp = do_fetch(url, 'json')
    problems = _common('json', route, resp, url)
    parsed = None
    if resp.status is not None and resp.body:
        try:
            parsed = json.loads(resp.body)
        except ValueError as e:
            problems.append(_fail(f'Invalid JSON: {e}', url))
    if problems:
        return problems
    if not isinstance(parsed, dict) or not all(isinstance(v, str) for v in parsed.values()):
        return [_fail('Body is not a JSON object of string values', url)]
    lowered = {k.lower(): v.lower() for k, v in parsed.items()}
    if 'message' not in lowered:
        return [_fail("Missing required key 'message'", url)]
    if lowered['message'] != HELLO:
        return [_fail(f"Expected message 'Hello, World!', got '{lowered['message']}'", url)]
    extra = [k for k in parsed if k.lower() != 'message']
    if extra:
        problems.append(_warn('Extra JSON keys, consider removing: ' + ', '.join(extra), url))
    problems += _status(resp, url)
    problems += _headers_findings('json', resp, url, lambda: do_fetch(url, 'json'), date_delay)
    return problems


def _verify_plaintext(base_url, route, do_fetch, date_delay):
    url = base_url + route
    resp = do_fetch(url, 'plaintext')
    problems = _common('plaintext', route, resp, url)
    if problems:
        return problems
    body = resp.body.lower()
    if HELLO.encode() not in body:
        return [_fail("Body does not contain 'Hello, World!'", url)]
    extra = len(body) - len(HELLO)
    if extra > 0:
        problems.append(_warn(f"Body has {extra} byte(s) more than 'Hello, World!'", url))
    problems += _status(resp, url)
    problems += _headers_findings('plaintext', resp, url,
                                  lambda: do_fetch(url, 'plaintext'), date_delay)
    return problems


_RULES = {'json': _verify_json, 'plaintext': _verify_plaintext}


def unsupported_reason(endpoint, test):
    """Why the cell cannot be verified (spec 010 R-14), or None. Needs no server."""
    info = ENDPOINTS.get(endpoint)
    if info is None:
        return f'unknown endpoint {endpoint!r}'
    if info.stage not in VERIFIED_STAGES:
        return f'stage {info.stage}: declared, not verified'
    route = (test or {}).get(info.url_key)
    if not isinstance(route, str) or not route:
        return f'no {info.url_key} in benchmark_config.json'
    return None


def verify_cell(endpoint, base_url, test, do_fetch=fetch, date_delay=3.0):
    """Outcome of one cell `(endpoint)` against a running server.

    `test` is the benchmark_config.json test entry (its `*_url` keys).
    Stage B and C endpoints, unknown endpoints and endpoints with no URL key
    are `unsupported` (spec 010 R-14). A warning never fails a cell.
    """
    reason = unsupported_reason(endpoint, test)
    if reason:
        return Outcome(UNSUPPORTED, reason)
    route = test[ENDPOINTS[endpoint].url_key]
    findings = _RULES[endpoint](base_url.rstrip('/'), route, do_fetch, date_delay)
    failures = [f for f in findings if f.level == 'fail']
    if failures:
        return Outcome(FAILED, failures[0].message, findings)
    return Outcome(VERIFIED, None, findings)
