import argparse
import glob
import os
import socket
import sys
import json
import signal
import time
import traceback
from toolset.benchmark import suites
from toolset.benchmark.benchmarker import Benchmarker
from toolset.utils.scaffolding import Scaffolding
from toolset.utils.audit import Audit
from toolset.utils import resources, summary
from toolset.utils import cleaner
from toolset.utils import catalog_source
from toolset.utils.benchmark_config import BenchmarkConfig
from toolset.utils.output_helper import log

# Enable cross-platform colored output
from colorama import init, Fore
init()


class StoreSeqAction(argparse.Action):
    '''
    Helper class for parsing a sequence from the command line
    '''

    def __init__(self, option_strings, dest, nargs=None, **kwargs):
        super().__init__(
            option_strings, dest, type=str, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, self.parse_seq(values))

    def parse_seq(self, argument):
        result = argument.split(',')
        sequences = [x for x in result if ":" in x]
        for sequence in sequences:
            try:
                (start, step, end) = sequence.split(':')
            except ValueError:
                log("  Invalid: {!s}".format(sequence), color=Fore.RED)
                log("  Requires start:step:end, e.g. 1:2:10", color=Fore.RED)
                raise
            result.remove(sequence)
            result = result + list(range(int(start), int(end), int(step)))
        return [abs(int(item)) for item in result]


class UsageErrorParser(argparse.ArgumentParser):
    '''
    argparse exits 2 on a usage error; SSGBerk usage errors exit 1 (R-3).
    '''

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, '%s: error: %s\n' % (self.prog, message))


###################################################################################################
# Parser Builder
###################################################################################################
def build_parser():
    '''
    Builds and returns the argument parser for the toolset.
    '''
    parser = UsageErrorParser(
        description="Run the Static Site Generator Benchmarks (SSGBerk) suite.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        allow_abbrev=False,
        epilog='''If an argument includes (type int-sequence), then it accepts integer lists in multiple forms.
        Using a single number e.g. 5 will create a list [5]. Using commas will create a list containing those
        values e.g. 1,3,6 creates [1, 3, 6]. Using three colon-separated numbers of start:step:end will create a
        list, using the semantics of python's range function, e.g. 1:3:15 creates [1, 4, 7, 10, 13] while
        0:1:5 creates [0, 1, 2, 3, 4]
        ''')

    # Catalog source (spec 012)
    parser.add_argument(
        '--catalog',
        default=None,
        help='Locked catalog id from catalogs.lock.json (default: ssg). With ./ssgberk, '
             'the locked commit is fetched into .catalogs/<id> when --catalog-dir is absent'
    )
    parser.add_argument(
        '--catalog-dir',
        default=None,
        help='Catalog checkout to run (a path inside the toolset container; ./ssgberk '
             'mounts the host path you give it at /catalog). Default: frameworks/ under FWROOT'
    )
    parser.add_argument(
        '--no-index-check',
        action='store_true',
        default=False,
        help='Skip the catalog index checks (./ssgberk runs the catalog index.check command in an isolated container)'
    )

    # Suite options
    parser.add_argument(
        '--audit',
        action='store_true',
        default=False,
        help='Audits framework tests for inconsistencies'
    )
    parser.add_argument(
        '--clean',
        action='store_true',
        default=False,
        help='Removes the results directory'
    )
    parser.add_argument(
        '--new',
        action='store_true',
        default=False,
        help='Initialize a new framework test'
    )
    parser.add_argument(
        '--quiet',
        action='store_true',
        default=False,
        help='Only print a limited set of messages to stdout, keep the bulk of messages in log files only'
    )
    parser.add_argument(
        '--results-name',
        help='Gives a name to this set of results, formatted as a date',
        default='(unspecified, datetime = %Y-%m-%d %H:%M:%S)'
    )
    parser.add_argument(
        '--results-environment',
        help='Describes the environment in which these results were gathered',
        default='(unspecified, hostname = %s)' % socket.gethostname()
    )
    parser.add_argument(
        '--results-upload-uri',
        default=None,
        help='A URI where the in-progress results.json file will be POSTed periodically'
    )
    parser.add_argument(
        '--parse',
        help='Parses the results of the given timestamp and merges that with the latest results'
    )

    parser.add_argument(
        '--profile',
        choices=['core', 'extended'],
        default='core',
        help='Benchmark profile; core and extended are separate result series'
    )

    parser.add_argument(
        '--require-conformance',
        action='store_true',
        default=False,
        help='Treat a run without SSGBERK_CONFORMANCE_OK as nonconformant '
             '(default off until ssg-frameworks spec 006 Task 27)'
    )

    # Test options
    parser.add_argument(
        '--test',
        default=None,
        nargs='+',
        help='names of tests to run'
    )
    parser.add_argument(
        '--test-dir',
        nargs='+',
        dest='test_dir',
        help='name of framework directory containing all tests to run'
    )
    parser.add_argument(
        '--test-lang',
        nargs='+',
        dest='test_lang',
        help='name of language directory containing all tests to run'
    )
    parser.add_argument(
        '--exclude',
        default=None,
        nargs='+',
        help='names of tests to exclude'
    )
    parser.add_argument(
        '--type',
        choices=[
            'all', 'datarate'
        ],
        nargs='+',
        default=['all'],
        help='which type of test to run'
    )
    parser.add_argument(
        '-m',
        '--mode',
        choices=['benchmark', 'debug'],
        default='benchmark',
        help='Debug mode will skip verification and leave the server running.'
    )
    parser.add_argument(
        '--list-tests',
        action='store_true',
        default=False,
        help='lists all the known tests that can run'
    )
    parser.add_argument(
        '-v', '--verbose', action='store_true', default=False,
        help='Run the generator build command in verbose mode')

    # Benchmark options
    parser.add_argument(
        '--duration',
        default=15,
        help='Time in seconds that each test should run for.'
    )
    parser.add_argument(
        '-nf', '--number-of-files', default='10',
        help='Number of markdown posts generated for each build')
    parser.add_argument(
        '-cs', '--content-size',
        choices=list(suites.CONTENT_SIZES),
        default='0.500',
        help='Size of each post in KB (0.500 = one paragraph, 5 = 10 blocks, 50 = 100 blocks)')
    parser.add_argument(
        '-mr', '--min-runs', default='3',
        help='Number of timed hyperfine runs per build')
    parser.add_argument(
        '--suite',
        choices=suites.names(),
        default=None,
        help='Run a named suite of (number of files, content size) cells; '
             'cannot be combined with -nf, -cs or -mr')
    parser.add_argument(
        '--cell',
        type=int,
        default=None,
        help='With --suite, run only the cell with this 0-based index '
             '(one GitHub Actions job per cell)')
    parser.add_argument(
        '--no-cache',
        action='store_true',
        default=False,
        help='Build generator images without the Docker layer cache')
    parser.add_argument(
        '--quality',
        action='store_true',
        default=False,
        help='After the timed runs, audit the output of the last build (Lighthouse, SEO '
             'signals, HTML, accessibility, links, weight); untimed. With --suite, only in '
             'the cell nf50-cs5 (spec 009)')
    # Resource limits applied to every generator container of the run
    parser.add_argument(
        '--cpus',
        type=float,
        default=4.0,
        help='CPUs allotted to each generator container (default: 4)')
    parser.add_argument(
        '--memory',
        type=resources.parse_memory,
        default=resources.parse_memory('8g'),
        help='Memory limit per generator container, swap disabled, e.g. 8g (default: 8g)')
    parser.add_argument(
        '--cpuset',
        default='auto',
        help="CPUs to pin containers to: 'auto' (highest-numbered CPUs, leaving CPU 0 "
             "to the host), 'none', or a list such as 2-5 (default: auto)")
    parser.add_argument(
        '--allow-concurrent',
        action='store_true',
        default=False,
        help='Run even if another SSGBerk run is active; if one is found, results '
             'are marked concurrent and not ranked (protocol.allowConcurrent '
             'records the flag either way)')
    parser.add_argument(
        '--server-host',
        default='ssgberk-server',
        help='Hostname/IP for application server'
    )

    # Network options
    parser.add_argument(
        '--network-mode',
        default=None,
        help='The network mode to run docker in')

    return parser


def _cell_fingerprint(config):
    '''environment.fingerprint of a finished cell's results.json, or None.'''
    path = os.path.join(config.results_root, config.timestamp, 'results.json')
    try:
        with open(path) as f:
            return (json.load(f).get('environment') or {}).get('fingerprint')
    except (OSError, ValueError, AttributeError):
        return None


SUITE_CONFLICTS = ('-nf', '--number-of-files', '-cs', '--content-size',
                   '-mr', '--min-runs')


def run_suite(args):
    '''
    Runs every cell of the suite (or only the cell args.cell), one Benchmarker
    per cell, then writes suite.json.
    '''
    suite = suites.load(args.suite)
    only = getattr(args, 'cell', None)
    if only is not None and not 0 <= only < len(suite.cells):
        log("--cell %d is out of range: suite %s has cells 0-%d" % (
            only, suite.name, len(suite.cells) - 1), color=Fore.RED)
        return 1
    selected = [(i, c) for i, c in enumerate(suite.cells)
                if only is None or i == only]
    profile = args.profile
    base = BenchmarkConfig(args)
    start = int(round(time.time() * 1000))
    cells = []
    benchmarker = None
    any_failed = False
    aborted = None
    fingerprint = None

    def stop(signum=None, frame=None):
        # Benchmarker.stop() ends in sys.exit(0); an interrupted suite is a failure
        try:
            if benchmarker is not None:
                benchmarker.stop(signum, frame)
        finally:
            raise SystemExit(1)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        for position, (index, cell) in enumerate(selected):
            config = base.for_cell(suite, cell, index)
            benchmarker = Benchmarker(config)
            order = suites.rotate([t.name for t in benchmarker.tests], index)
            benchmarker.tests.sort(key=lambda t: order.index(t.name))
            if benchmarker.run():
                any_failed = True
            if getattr(benchmarker, 'aborted', None):
                # refused to start: stop the whole suite, no further cells or cooldown
                aborted = benchmarker.aborted
                break
            results = benchmarker.results
            if fingerprint is None:
                fingerprint = _cell_fingerprint(config)
            cells.append({
                'index': index,
                'numberOfFiles': cell.number_of_files,
                'contentSize': cell.content_size,
                'dir': suites.cell_dir(profile, cell),
                'order': order,
                'succeeded': len(results.succeeded.get('datarate', [])),
                'failed': len(results.failed.get('datarate', [])),
                'unsupported': len(results.unsupported.get('datarate', [])),
            })
            if position < len(selected) - 1 and suite.cooldown_seconds:
                time.sleep(suite.cooldown_seconds)
    except (Exception, KeyboardInterrupt, SystemExit) as e:
        log("A fatal error has occurred", color=Fore.RED)
        log(traceback.format_exc())
        aborted = getattr(benchmarker, 'aborted', None) or \
            "%s: %s" % (type(e).__name__, e)
        try:
            if benchmarker is not None:
                benchmarker.stop()
        except BaseException:
            pass  # Benchmarker.stop() exits with 0; we return 1 regardless
        return 1
    finally:
        out = os.path.join(base.results_root, base.timestamp, 'suite.json')
        doc = {
            'schemaVersion': 1, 'suite': suite.name,
            'version': suite.version, 'profile': profile,
            'startTime': start,
            'completionTime': int(round(time.time() * 1000)),
            'cells': cells,
        }
        if fingerprint:
            doc['fingerprint'] = fingerprint
        if only is not None:
            doc['cell'] = only
        if aborted:
            doc['aborted'] = aborted
        with open(out, 'w') as f:
            json.dump(doc, f, indent=2)
        try:
            languages = {t.name: getattr(t, 'language', '')
                         for t in getattr(benchmarker, 'tests', [])}
            summary.write_suite_summary(os.path.dirname(out), languages)
        except Exception as e:  # a summary problem must not mask the suite result
            log("Error writing suite summary: %s" % e)

    if aborted:
        log("Suite aborted: %s" % aborted, color=Fore.RED)
        return 1
    return 1 if any_failed else 0


###################################################################################################
# Main
###################################################################################################
def main(argv=None):
    '''
    Runs the toolset.
    '''
    # Do argv default this way, as doing it in the functional declaration sets it at compile time
    if argv is None:
        argv = sys.argv

    args = build_parser().parse_args(argv[1:])

    if args.cell is not None and not args.suite:
        log("--cell requires --suite", color=Fore.RED)
        return 1

    if not (args.parse or args.clean or args.new):
        # Refuse an unsupported or stale catalog before anything is built (spec 012 R-6)
        try:
            args.catalog_provenance = catalog_source.preflight(
                catalog_source.resolve_root(os.getenv('FWROOT', ''), args.catalog_dir),
                args.catalog, skip_index=args.no_index_check)
        except catalog_source.CatalogError as e:
            log(str(e), color=Fore.RED)
            return 1

    if args.suite:
        explicit = [a for a in argv[1:] if a.split('=')[0] in SUITE_CONFLICTS]
        if args.parse:
            explicit.append('--parse')
        explicit += [flag for flag, on in (
            ('--clean', args.clean), ('--audit', args.audit),
            ('--new', args.new), ('--list-tests', args.list_tests)) if on]
        if explicit:
            log("--suite cannot be combined with %s" % ", ".join(explicit),
                color=Fore.RED)
            return 1
        return run_suite(args)

    if args.parse:
        # Validate before BenchmarkConfig/Benchmarker, which create the directory
        results_dir = os.path.join(os.getenv('FWROOT', ''), 'results', args.parse)
        if not glob.glob(os.path.join(results_dir, '*', '*', 'raw.txt')):
            log("Cannot --parse %s: no raw.txt files found under %s" %
                (args.parse, results_dir), color=Fore.RED)
            return 1

    config = BenchmarkConfig(args)
    benchmarker = Benchmarker(config)

    def interrupted(signum=None, frame=None):
        # Benchmarker.stop() ends in sys.exit(0); an interrupted run is a failure
        try:
            benchmarker.stop(signum, frame)
        finally:
            raise SystemExit(128 + (signum or signal.SIGINT))

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)

    try:
        if config.new:
            Scaffolding(benchmarker)

        elif config.audit:
            Audit(benchmarker).start_audit()

        elif config.clean:
            cleaner.clean(benchmarker.results)
            benchmarker.docker_helper.clean()

        elif config.list_tests:
            all_tests = benchmarker.metadata.gather_tests()

            for test in all_tests:
                log(test.name)

        elif config.parse:
            all_tests = benchmarker.metadata.gather_tests()

            # Keep the metadata of the original run; recompute only the outcomes
            benchmarker.results.reparse(all_tests)

        else:
            if benchmarker.run():
                return 1

    except Exception:
        tb = traceback.format_exc()
        log("A fatal error has occurred", color=Fore.RED)
        log(tb)
        # try one last time to stop docker containers on fatal error
        try:
            benchmarker.stop()
        except:
            sys.exit(1)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
