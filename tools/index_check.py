#!/usr/bin/env python3
"""Run a catalog's `index.check` command. Python 3 standard library only.

    python3 tools/index_check.py <catalog-dir> [--catalog ID]

THIS EXECUTES CATALOG CODE (spec 010 R-20, spec 012 R-6). `./ssgberk` starts it
only inside a throwaway container with no network, no Docker socket, no
credentials, a read-only root file system and a read-only catalog, never in the
toolset container. Do not run it on a catalog you do not trust outside such a
sandbox. Exit 0 when the index is current; exit 1 with one line on stdout when it
is stale, the manifest is unsupported or the catalog cannot be read.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from toolset.utils import catalog_source as cs  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('catalog_dir')
    ap.add_argument('--catalog', default=None, help='expected catalog id')
    args = ap.parse_args(argv)
    root = os.path.abspath(args.catalog_dir)
    try:
        if not os.path.isdir(root):
            raise cs.CatalogError(f'catalog directory {root} does not exist')
        manifest, _ = cs.load_manifest(root, args.catalog)
        problem = cs.run_index_check(root, manifest)
    except cs.CatalogError as e:
        problem = str(e)
    if problem:
        print(problem)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
