#!/usr/bin/env python3
"""Work with the catalog source lock (spec 012). Python 3 standard library only.

    python3 tools/catalog_lock.py validate [--lock FILE]
    python3 tools/catalog_lock.py list
    python3 tools/catalog_lock.py default
    python3 tools/catalog_lock.py get <id> <repository|commit|contract|runnable>
    python3 tools/catalog_lock.py materialize <id> [--dest DIR] [--remote URL] [--any]
    python3 tools/catalog_lock.py verify <id> <dir>

`materialize` makes DIR (default `.catalogs/<id>`) a clean checkout of the locked
commit, prints its absolute path and refuses a catalog that is not runnable
unless `--any` is given. It never deletes or overwrites a directory it does not
recognize. `verify` exits 1 with one line per violation when DIR is not a clean
checkout at the locked commit (CI runs it right after checkout). Lock errors
and violations exit 1; usage errors exit 2.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from toolset.utils import catalog_source as cs  # noqa: E402


def _default_dest(catalog_id):
    return os.path.join(cs.ROOT, '.catalogs', catalog_id)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('--lock', default=None, help='lock file (default: catalogs.lock.json)')
    sub = ap.add_subparsers(dest='command', required=True)
    sub.add_parser('validate')
    sub.add_parser('list')
    sub.add_parser('default')
    p = sub.add_parser('get')
    p.add_argument('id')
    p.add_argument('field', choices=('repository', 'commit', 'contract', 'runnable'))
    p = sub.add_parser('materialize')
    p.add_argument('id')
    p.add_argument('--dest', default=None)
    p.add_argument('--remote', default=None)
    p.add_argument('--any', action='store_true', help='also materialize a catalog that is not runnable')
    p = sub.add_parser('verify')
    p.add_argument('id')
    p.add_argument('dir')
    args = ap.parse_args(argv)

    try:
        lock = cs.load_lock(args.lock)
        if args.command == 'validate':
            print(f"ok: {len(lock['catalogs'])} catalogs, default {lock['default']}")
        elif args.command == 'list':
            for e in lock['catalogs']:
                state = 'runnable' if e['runnable'] else 'not runnable: ' + e['reason']
                print(f"{e['id']}\t{e['commit']}\t{e['contract']}\t{state}")
        elif args.command == 'default':
            print(lock['default'])
        elif args.command == 'get':
            value = cs.get_entry(lock, args.id)[args.field]
            print(str(value).lower() if isinstance(value, bool) else value)
        elif args.command == 'materialize':
            entry = cs.get_entry(lock, args.id)
            if not args.any:
                cs.require_runnable(entry)
            dest = args.dest or _default_dest(args.id)
            print(f'materializing {args.id} at {entry["commit"]}', file=sys.stderr)
            print(cs.materialize(lock, args.id, dest, args.remote))
        else:
            problems = cs.verify(lock, args.id, os.path.abspath(args.dir))
            for line in problems:
                print(line)
            return 1 if problems else 0
    except cs.CatalogError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
