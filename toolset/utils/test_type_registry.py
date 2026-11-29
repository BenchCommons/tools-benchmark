"""Test types of the catalog contract as data (spec 011 R-1).

Stdlib only and free of imports from the test type modules, so the catalog
checker can ask "does this type need a runner?" without Docker or `requests`.
`execution` is the model of spec 011: a `runner` type runs the canonical runner
inside the container (datarate, algorithm); a `server` type starts a server in
the container and BT drives it from outside (http).
"""
from collections import namedtuple

TestTypeInfo = namedtuple('TestTypeInfo', 'name execution parameters config_keys')

RUNNER = 'runner'
SERVER = 'server'

TEST_TYPES = {
    'datarate': TestTypeInfo(
        'datarate', RUNNER, ('numberOfFiles', 'contentSize'), ('content', 'config')),
    'algorithm': TestTypeInfo(
        'algorithm', RUNNER, ('algorithm', 'n', 'dataset'),
        ('algorithm', 'run_command', 'build_command')),
    'http': TestTypeInfo(
        'http', SERVER, ('endpoint', 'concurrency', 'durationSeconds'),
        ('port', 'json_url', 'plaintext_url', 'db_url', 'query_url', 'fortune_url',
         'update_url', 'cached_query_url')),
}


def get(name):
    """The registry entry for `name`; KeyError for an unknown test type."""
    return TEST_TYPES[name]


def needs_runner(names):
    """True when at least one of the test types runs a runner in the container."""
    return any(get(n).execution == RUNNER for n in names)
