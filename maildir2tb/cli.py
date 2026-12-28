import argparse
import signal
import sqlite3
import sys
from pathlib import Path
from . import __version__
from .converter import convert
from .safety import ConversionError


def main(argv=None):
    parser = argparse.ArgumentParser(description='Convert a quiescent Maildir tree to Thunderbird mboxrd. Close Thunderbird before writing its Local Folders. Never modifies source mail.')
    parser.add_argument('--version', action='version', version=__version__)
    parser.add_argument('--retry', metavar='FILE', help='retry listed messages in their original folders with Thunderbird closed')
    parser.add_argument('source_maildir')
    parser.add_argument('target_thunderbird_folder')
    args = parser.parse_args(argv)
    def report_failure(path, reason):
        print(f'Skipped {path!r}: {reason}', file=sys.stderr)

    def terminate(signum, frame):
        raise KeyboardInterrupt()
    old = signal.signal(signal.SIGTERM, terminate)
    try:
        summary = convert(args.source_maildir, args.target_thunderbird_folder,
                          retry=args.retry, on_failure=report_failure)
    except KeyboardInterrupt:
        print('Interrupted; unpublished staging removed.', file=sys.stderr)
        return 130
    except (ConversionError, OSError, ValueError, sqlite3.Error) as error:
        print(f'Conversion failed: {error}', file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, old)
    for rename in summary['folder_renames']:
        print(f'Warning: folder {rename["source"]!r} mapped to {rename["destination"]!r} (: replaced with --).', file=sys.stderr)
    if 'recovered_messages' in summary:
        print(f'Recovered {summary["recovered_messages"]} messages in the original hierarchy.')
    print(f'Converted {summary["messages"]} messages in {summary["folders"]} folders under {summary["root"]!r}; '
          f'{summary["skipped_empty"]} empty files skipped; '
          f'{summary["skipped_tmp"]} tmp files skipped; {summary["ignored_files"]} metadata/other files excluded; '
          f'{summary["warnings"]} warnings. See the output manifest for details.')
    if summary['failed_messages']:
        report = Path(args.target_thunderbird_folder)/('.maildir2tb-' + summary['root'])/'failures.jsonl'
        print(f'Partial import published. {summary["failed_messages"]} messages failed. '
              f'After correcting copies, retry with --retry {str(report)!r}', file=sys.stderr)
        return 3
    return 0
