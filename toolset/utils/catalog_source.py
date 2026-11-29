"""Catalog source lock and provenance (spec 012).

Stdlib only. `catalogs.lock.json` maps each supported catalog id to a repository
and a full commit SHA. This module validates the lock, materializes a locked
catalog into a directory, checks that a checkout really is at the locked
commit, loads the catalog manifest (or BT's built-in `ssg` one), and describes
the checkout as the `catalog` object of results.json (spec 010 R-19).

It never deletes anything: a directory that is not a clean checkout of the
locked commit is reported, not replaced.
"""
import json
import os
import re
import subprocess

from toolset.utils.jsonschema_lite import validate

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOCK_PATH = os.path.join(ROOT, 'catalogs.lock.json')
LOCK_SCHEMA_PATH = os.path.join(ROOT, 'schema', 'catalogs.lock.schema.json')
CATALOG_SCHEMA_PATH = os.path.join(ROOT, 'schema', 'catalog.schema.json')

# Test types the `./ssgberk` toolset can run end to end. A catalog may be marked
# runnable only when every test type it declares is in this tuple (spec 012 R-3).
RUNNABLE_TEST_TYPES = ('datarate',)
SUPPORTED_CONTRACT = (1, 1)

# Spec 010 plan.md: the manifest BT assumes for `ssg` while the pinned catalog
# has no catalog.json of its own.
BUILTIN_MANIFESTS = {
    'ssg': {
        'contractVersion': 1,
        'name': 'ssg',
        'testTypes': ['datarate'],
        'implementations': '*/*',
        'runner': {'file': 'build.sh', 'canonical': 'Go/hugo/build.sh'},
        'metadata': {'file': 'generator.json', 'schema': 'schema/generator.schema.json'},
        'index': {'file': 'generators.json', 'key': 'generators',
                  'check': 'python3 tools/build_index.py --check'},
    },
}

# Complete-string checks (re.fullmatch). The schema patterns use `$`, which Python
# lets match before a trailing newline, so the lock is also checked with these.
COMMIT_RE = re.compile(r'[0-9a-f]{40}')
REPOSITORY_RE = re.compile(r'https://github\.com/BenchCommons/([A-Za-z0-9][A-Za-z0-9._-]*)')

# `lock` values of the results.json catalog object (spec 012 R-8).
LOCKED, DIRTY, UNLOCKED = 'locked', 'dirty', 'unlocked'


class CatalogError(Exception):
    """A catalog source problem with a one-line, user-facing message."""


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise CatalogError(f'{path}: cannot read JSON: {e}') from None


def validate_lock(doc):
    """One message per violation of the lock format; an empty list means valid."""
    schema = _read_json(LOCK_SCHEMA_PATH)
    problems = list(validate(doc, schema))
    if problems:
        return problems
    seen = set()
    for n, entry in enumerate(doc['catalogs']):
        label = f"/catalogs/{n} ({entry['id']})"
        if not COMMIT_RE.fullmatch(entry['commit']):
            problems.append(f'{label}: commit must be 40 lowercase hex characters, nothing else')
        repo = REPOSITORY_RE.fullmatch(entry['repository'])
        if not repo or repo.group(1).endswith('.git') or repo.group(1) in ('.', '..'):
            problems.append(f'{label}: repository must be https://github.com/BenchCommons/<name> '
                            'with a plain name (no .git suffix, no trailing characters)')
        if entry['id'] in seen:
            problems.append(f"{label}: duplicate catalog id {entry['id']!r}")
        seen.add(entry['id'])
        types = entry['testTypes']
        if entry['runnable']:
            if not types:
                problems.append(f'{label}: a runnable catalog declares at least one test type')
            for t in types:
                if t not in RUNNABLE_TEST_TYPES:
                    problems.append(f'{label}: test type {t!r} is not runnable by ./ssgberk '
                                    f'(runnable: {", ".join(RUNNABLE_TEST_TYPES)})')
            if entry['contract'] == 'none':
                problems.append(f'{label}: a runnable catalog needs contract built-in or manifest')
        elif not entry.get('reason'):
            problems.append(f'{label}: a catalog that is not runnable needs a reason')
        if entry['contract'] == 'built-in' and entry['id'] not in BUILTIN_MANIFESTS:
            problems.append(f"{label}: BT has no built-in manifest for {entry['id']!r}")
    if doc['default'] not in seen:
        problems.append(f"/default: {doc['default']!r} is not a locked catalog")
    else:
        default = next(e for e in doc['catalogs'] if e['id'] == doc['default'])
        if not default['runnable']:
            problems.append(f"/default: {doc['default']!r} is not runnable")
    return problems


def load_lock(path=None):
    """The validated lock document, or CatalogError."""
    path = path or LOCK_PATH
    doc = _read_json(path)
    problems = validate_lock(doc)
    if problems:
        raise CatalogError(f'{path}: ' + '; '.join(problems))
    return doc


def get_entry(lock, catalog_id):
    for entry in lock['catalogs']:
        if entry['id'] == catalog_id:
            return entry
    known = ', '.join(e['id'] for e in lock['catalogs'])
    raise CatalogError(f'catalog {catalog_id!r} is not in catalogs.lock.json (locked: {known})')


def require_runnable(entry):
    if not entry['runnable']:
        raise CatalogError(f"catalog {entry['id']!r} is locked but not runnable: {entry['reason']}")
    return entry


def resolve_root(fw_root, catalog_dir=None):
    """The catalog directory a run uses: --catalog-dir, else frameworks/ under FWROOT."""
    return os.path.abspath(catalog_dir) if catalog_dir else os.path.join(fw_root, 'frameworks')


# git settings that can make git run a program named by a repository's own config.
# They are overridden on every call, so a catalog's .git/config cannot use them.
_GIT_HARDENING = ('-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                  '-c', 'core.sshCommand=false', '-c', 'protocol.ext.allow=never',
                  '-c', 'safe.directory=*')

# Local repository config a catalog's .git may carry. Anything else (filter.*,
# diff.*, merge.*, include*, core.pager, alias.*, url.*, ...) can name a program
# that `git status` or another read would run, so the working tree is not
# inspected (dirty is None) and the checkout is never reported as locked.
_PLAIN_CONFIG = re.compile(
    r'core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|'
    r'precomposeunicode|symlinks)=.*'
    r'|core\.(autocrlf|eol|safecrlf|longpaths)=.*'
    r'|remote\.[^.=\s]+\.(url|fetch|tagopt|prune)=.*'
    r'|branch\.[^=\s]+\.(remote|merge|rebase)=.*'
    r'|(user\.(name|email|signingkey)|commit\.gpgsign|tag\.gpgsign|gc\.auto|protocol\.version'
    r'|pull\.(rebase|ff)|fetch\.prune|init\.defaultbranch)=.*')


def _git(root, *args, timeout=300):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    try:
        return subprocess.run(['git', *_GIT_HARDENING, '-C', root, *args], capture_output=True,
                              text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, '', str(e))


def _plain_config(root):
    """True when the checkout's own git config has only plain keys (see _PLAIN_CONFIG)."""
    listing = _git(root, 'config', '--local', '--no-includes', '--list')
    if listing.returncode:
        return False
    return all(_PLAIN_CONFIG.fullmatch(line) for line in listing.stdout.splitlines() if line)


def checkout_state(root):
    """(commit, dirty) of the git checkout rooted at `root`, as `git` reports them.

    (None, None) when `root` is not itself the top level of a git checkout; a
    directory inside another repository (for example a plain frameworks/ folder
    inside the tool checkout) must not report the parent's commit. `dirty` is
    None when the tree was not inspected: the git call failed, or the checkout's
    config is not plain (see _PLAIN_CONFIG) and `git status` could run a
    program from it. Nothing in the catalog is executed to learn the commit.
    """
    if not os.path.isdir(root):
        return None, None
    top = _git(root, 'rev-parse', '--show-toplevel')
    if top.returncode or os.path.realpath(top.stdout.strip()) != os.path.realpath(root):
        return None, None
    head = _git(root, 'rev-parse', 'HEAD')
    if head.returncode:
        return None, None
    if not _plain_config(root):
        return head.stdout.strip(), None
    status = _git(root, '--no-optional-locks', 'status', '--porcelain')
    if status.returncode:
        return head.stdout.strip(), None
    # a modified file can be hidden from `status` with assume-unchanged or skip-worktree
    # (`ls-files -v` marks those with a lowercase letter or S)
    hidden = _git(root, 'ls-files', '-v')
    if hidden.returncode:
        return head.stdout.strip(), None
    flagged = any(line[:1] not in ('H', 'M', 'R', 'C', 'K', '?') and line[:1] != ''
                  for line in hidden.stdout.splitlines())
    return head.stdout.strip(), bool(status.stdout.strip()) or flagged


def _is_unborn(root):
    """True for a directory holding only a `.git` with no commit (an interrupted materialize)."""
    if os.listdir(root) != ['.git']:
        return False
    return _git(root, 'rev-parse', '--verify', '-q', 'HEAD').returncode != 0 and \
        _git(root, 'rev-parse', '--git-dir').returncode == 0


def verify(lock, catalog_id, root):
    """Violations that make `root` something other than the locked checkout."""
    entry = get_entry(lock, catalog_id)
    commit, dirty = checkout_state(root)
    if commit is None:
        return [f'{root}: not the top level of a git checkout']
    problems = []
    if commit != entry['commit']:
        problems.append(f"{root}: HEAD is {commit}, the lock pins {entry['commit']}")
    if dirty:
        problems.append(f'{root}: has uncommitted changes')
    elif dirty is None:
        problems.append(f'{root}: cannot tell whether the tree is clean (git failed or the '
                        'checkout config is not plain)')
    return problems


def materialize(lock, catalog_id, dest, remote=None):
    """Make `dest` a clean checkout of the locked commit and return `dest`.

    `remote` replaces the locked repository URL (mirrors and tests); the commit
    is verified either way. A directory that is not a clean git checkout is
    reported and left alone.
    """
    entry = get_entry(lock, catalog_id)
    wanted = entry['commit']
    dest = os.path.abspath(dest)
    if os.path.exists(dest) and not os.path.isdir(dest):
        raise CatalogError(f'{dest} exists and is not a directory')
    if os.path.isdir(dest) and _is_unborn(dest):
        # a `git init` left by a fetch that failed earlier: fetch again, but only into a
        # config that cannot name a program (a smudge filter would run on checkout)
        if not _plain_config(dest):
            raise CatalogError(f'{dest} is an empty repository whose git config is not plain; '
                               'not fetching into it')
    elif os.path.isdir(dest) and os.listdir(dest):
        commit, dirty = checkout_state(dest)
        if commit is None:
            raise CatalogError(f'{dest} exists and is not a git checkout; move it or pass --dest')
        if dirty:
            raise CatalogError(f'{dest} has uncommitted changes; not touching it')
        if dirty is None:
            raise CatalogError(f'{dest}: cannot tell whether the tree is clean (git failed or the '
                               'checkout config is not plain); not touching it')
        if commit == wanted:
            return dest
    else:
        os.makedirs(dest, exist_ok=True)
        init = _git(dest, 'init', '-q')
        if init.returncode:
            raise CatalogError(f'git init failed in {dest}: {init.stderr.strip()}')
    fetch = _git(dest, 'fetch', '-q', '--depth', '1', remote or entry['repository'], wanted)
    if fetch.returncode:
        raise CatalogError(f"cannot fetch {wanted} from {remote or entry['repository']}: "
                           f'{fetch.stderr.strip()}')
    checkout = _git(dest, 'checkout', '-q', '--detach', wanted)
    if checkout.returncode:
        raise CatalogError(f'cannot check out {wanted} in {dest}: {checkout.stderr.strip()}')
    problems = verify(lock, catalog_id, dest)
    if problems:
        raise CatalogError('; '.join(problems))
    return dest


def load_manifest(root, catalog_id=None):
    """(manifest, source) for the catalog at `root`.

    `source` is 'catalog.json' or 'built-in'. Unsupported contract versions,
    manifests that do not validate, test types the toolset cannot run and a
    name that disagrees with `catalog_id` raise CatalogError.
    """
    path = os.path.join(root, 'catalog.json')
    if os.path.isfile(path):
        manifest = _read_json(path)
        problems = validate(manifest, _read_json(CATALOG_SCHEMA_PATH))
        if problems:
            raise CatalogError(f'{path}: ' + '; '.join(problems))
        version = manifest['contractVersion']
        if not SUPPORTED_CONTRACT[0] <= version <= SUPPORTED_CONTRACT[1]:
            raise CatalogError(f'{path}: contractVersion {version} is outside the supported range '
                               f'[{SUPPORTED_CONTRACT[0]}, {SUPPORTED_CONTRACT[1]}]')
        source = 'catalog.json'
    else:
        name = catalog_id or 'ssg'
        if name not in BUILTIN_MANIFESTS:
            raise CatalogError(f'{root}: no catalog.json and BT has no built-in manifest for '
                               f'{name!r}; the catalog contract (spec 010 R-1) is required')
        manifest, source = BUILTIN_MANIFESTS[name], 'built-in'
    if catalog_id and manifest['name'] != catalog_id:
        raise CatalogError(f"{root}: catalog.json names {manifest['name']!r}, not {catalog_id!r}")
    for t in manifest['testTypes']:
        if t not in RUNNABLE_TEST_TYPES:
            raise CatalogError(f"catalog {manifest['name']!r} declares test type {t!r}, which "
                               f'./ssgberk cannot run (runnable: {", ".join(RUNNABLE_TEST_TYPES)})')
    return manifest, source


def check_index(root, manifest):
    """Diagnostic when the catalog index file is missing, else None.

    Static only: nothing from the catalog is executed here. The toolset
    container has the Docker socket, so the catalog's own `index.check` command
    never runs in this process; `run_index_check` runs it, and only inside the
    isolated container that `./ssgberk` starts for it (spec 012 R-6).
    """
    index = manifest['index']
    if not os.path.isfile(os.path.join(root, index['file'])):
        return f"stale index: {index['file']} not found in {root}"
    return None


def run_index_check(root, manifest, timeout=300):
    """Run the manifest's `index.check` command in `root`; diagnostic or None.

    CATALOG CODE RUNS HERE (spec 010 R-20). Call it only from
    `tools/index_check.py` inside the isolated container (no network, no Docker
    socket, no credentials, read-only catalog). `true` and an absent command skip it.
    """
    problem = check_index(root, manifest)
    if problem:
        return problem
    command = manifest['index'].get('check')
    if not command or command == 'true':
        return None
    try:
        run = subprocess.run(command, shell=True, cwd=root, timeout=timeout,
                             capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        return f'stale index: `{command}` did not finish in {timeout} s'
    if run.returncode:
        tail = ' | '.join((run.stdout + run.stderr).strip().splitlines()[-3:])
        return f'stale index: `{command}` exited {run.returncode}: {tail}'
    return None


def describe(root, catalog_id=None, lock_path=None):
    """The results.json `catalog` object for the checkout at `root` (spec 012 R-8).

    {"name", "commit", "contractVersion", "lock", "lockedCommit", "dirty"}.
    `commit` is what `git rev-parse HEAD` reports in `root`, never the lock's
    value. `lock` is `locked` (HEAD is the locked commit, clean), `dirty` (HEAD
    is the locked commit with local changes) or `unlocked` (anything else:
    another commit, no lock entry, no readable lock, not a git checkout, or a
    tree that could not be inspected).
    Never raises: a catalog that cannot run is refused by `preflight`, not here.
    """
    name, version = catalog_id or 'ssg', None
    try:
        manifest, _ = load_manifest(root, catalog_id)
        name, version = manifest['name'], manifest['contractVersion']
    except CatalogError:
        # a catalog the toolset refuses still has an identity: read it leniently
        try:
            raw = _read_json(os.path.join(root, 'catalog.json'))
            name = raw['name'] if isinstance(raw.get('name'), str) else name
            version = raw.get('contractVersion')
        except (CatalogError, AttributeError):
            version = BUILTIN_MANIFESTS.get(name, {}).get('contractVersion')
    commit, dirty = checkout_state(root)
    locked = None
    try:
        locked = get_entry(load_lock(lock_path), name)['commit']
    except CatalogError:
        pass
    if commit is not None and commit == locked and dirty is not None:
        state = DIRTY if dirty else LOCKED
    else:
        state = UNLOCKED
    return {'name': name, 'commit': commit, 'contractVersion': version,
            'lock': state, 'lockedCommit': locked, 'dirty': dirty}


def preflight(root, catalog_id=None, lock_path=None, skip_index=False):
    """Refuse a catalog the toolset must not run; return its `catalog` object.

    An explicit `catalog_id` must be locked and runnable. Any directory must
    have a supported manifest and an index file (unless `skip_index`). The
    catalog's own `index.check` command is not run here (see `run_index_check`).
    """
    if not os.path.isdir(root):
        raise CatalogError(f'catalog directory {root} does not exist')
    if catalog_id:
        require_runnable(get_entry(load_lock(lock_path), catalog_id))
    manifest, _ = load_manifest(root, catalog_id)
    if not skip_index:
        problem = check_index(root, manifest)
        if problem:
            raise CatalogError(problem)
    return describe(root, catalog_id, lock_path)


def merge_provenance(items):
    """The single `catalog` object for results merged from several runs.

    Results of the same catalog must come from the same, known source commit
    (spec 012 R-9); anything else raises CatalogError: a different commit, a
    commit that is missing or malformed (unknown source identity never counts as
    equal), a different catalog, a different or non-integer `contractVersion`, a
    different or malformed `lockedCommit` (the runs were judged against different
    locks), a `lock` its own fields contradict (`locked` needs commit equal to
    lockedCommit and dirty false; `dirty` needs the same commits and dirty true),
    or a mix of inputs with and without `catalog`. Inputs that all lack
    `catalog` (results from before spec 012) merge as before. The merged `lock` is
    the weakest one (`unlocked` over `dirty` over `locked`); the merged `dirty` is
    None when any input's tree state is unknown, else True if any input was dirty.
    """
    found = [c for c in items if isinstance(c, dict)]
    if not found:
        return None
    if len(found) != len(items):
        raise CatalogError('cannot merge results with and without catalog provenance: '
                           'the source of the ones without it is unknown')
    for c in found:
        commit = c.get('commit')
        if not (isinstance(commit, str) and COMMIT_RE.fullmatch(commit)):
            raise CatalogError(f"cannot merge results of catalog {c.get('name')!r}: its source "
                               f'commit is unknown ({commit!r}), so it cannot be shown to match')
    by_name = {}
    for c in found:
        if not isinstance(c.get('name'), str):
            raise CatalogError(f"cannot merge results: catalog name {c.get('name')!r} is not a string")
        by_name.setdefault(c['name'], []).append(c)
    if len(by_name) > 1:
        raise CatalogError('cannot merge results of different catalogs: '
                           + ', '.join(sorted(map(str, by_name))))
    commits = sorted({c['commit'] for c in found})
    if len(commits) > 1:
        raise CatalogError(f"cannot merge results of catalog {found[0].get('name')!r} from "
                           f"different source commits: {', '.join(commits)}")
    name = found[0]['name']
    raw_versions = [c.get('contractVersion') for c in found]
    if any(isinstance(v, bool) or not isinstance(v, int) for v in raw_versions):
        raise CatalogError(f'cannot merge results of catalog {name!r}: a contractVersion is '
                           f'missing or not an integer ({", ".join(map(repr, raw_versions))})')
    versions = set(raw_versions)
    if len(versions) > 1:
        raise CatalogError(f'cannot merge results of catalog {name!r} recorded under different '
                           f'contract versions: {", ".join(map(str, sorted(versions)))}')
    raw_locked = [c.get('lockedCommit') for c in found]
    if any(v is not None and not (isinstance(v, str) and COMMIT_RE.fullmatch(v)) for v in raw_locked):
        raise CatalogError(f'cannot merge results of catalog {name!r}: a lockedCommit is malformed')
    locked = set(raw_locked)
    if len(locked) > 1:
        raise CatalogError(f'cannot merge results of catalog {name!r} that were judged against '
                           f'different locks: {", ".join(sorted(map(str, locked)))}')
    for c in found:
        # a claim the fields do not back is refused, never trusted (describe() cannot produce one)
        state, commit, pinned, dirty = c.get('lock'), c['commit'], c.get('lockedCommit'), c.get('dirty')
        if state == LOCKED and not (pinned is not None and commit == pinned and dirty is False):
            raise CatalogError(f'cannot merge results of catalog {name!r}: lock=locked contradicts '
                               f'commit={commit}, lockedCommit={pinned}, dirty={dirty!r}')
        if state == DIRTY and not (pinned is not None and commit == pinned and dirty is True):
            raise CatalogError(f'cannot merge results of catalog {name!r}: lock=dirty contradicts '
                               f'commit={commit}, lockedCommit={pinned}, dirty={dirty!r}')
    order = (LOCKED, DIRTY, UNLOCKED)
    # a lock value this code does not know counts as the weakest one and is written as such
    rank = [order.index(c['lock']) if c.get('lock') in order else 2 for c in found]
    merged = dict(found[0])
    merged['lock'] = order[max(rank)]
    # dirty is known only if every input knew it; one uninspected tree makes the merge unknown
    states = [c.get('dirty') for c in found]
    if any(not isinstance(d, bool) for d in states):
        merged['dirty'] = None
    else:
        merged['dirty'] = any(states)
    return merged
