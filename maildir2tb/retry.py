"""Merge verified retry records into a previously published partial import."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import signal
import stat

from .safety import ConversionError, exchange, open_relative, signature
from .writer import CHUNK


def _read(root, name):
    return os.fdopen(open_relative(root, name), 'rb')


def _metadata_snapshot(target_fd, name):
    fd = open_relative(target_fd, name, directory=True)
    try:
        expected = {'PARTIAL', 'summary.json', 'manifest.jsonl', 'failures.jsonl'}
        if set(os.listdir(fd)) != expected:
            raise ConversionError('Retry needs the original PARTIAL metadata directory with its failure list')
        result = {'': signature(os.fstat(fd))}
        for entry in expected:
            st = os.stat(entry, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ConversionError('Unsafe retry metadata file')
            result[entry] = signature(st)
        return result
    finally:
        os.close(fd)


def _results(stream):
    for line in stream:
        item = json.loads(line)
        if item['type'] in ('message', 'failed') or item.get('reason') == 'empty':
            yield item


def _copy_record(src, dst, record, combined, original=None):
    length = record['length']
    if record['offset'] != src.tell() or length <= 0:
        raise ConversionError('Inconsistent mailbox offsets in retry manifest')
    record['offset'] = dst.tell()
    while length:
        chunk = src.read(min(length, CHUNK))
        if not chunk:
            raise ConversionError('Truncated mailbox during retry')
        if original is not None:
            original.update(chunk)
        combined.update(chunk)
        dst.write(chunk)
        length -= len(chunk)


def _merge(target_fd, stage, meta, delta, paths, folders):
    # Both manifests are ordered by logical folder and source path. The first
    # import's failed records are the insertion points for recovered messages.
    payload = stage/'payload'
    merged = stage/'merged'
    metadata = merged/meta
    metadata.mkdir(parents=True, mode=0o700)
    snapshot = _metadata_snapshot(target_fd, meta)
    with _read(target_fd, meta+'/summary.json') as stream:
        summary = json.load(stream)
    if (summary['version'] != 1 or summary['root'] != delta['root']
            or summary['attempt'] + 1 != delta['attempt']):
        raise ConversionError('Stale retry list or incorrect destination')
    boxes = {item['path']: item for item in summary['mailboxes']}
    changed = {item['path'] for item in delta['mailboxes'] if item['size']}
    expected = {}
    remaining = 0
    failures = metadata/'failures.jsonl'
    with (_read(target_fd, meta+'/manifest.jsonl') as original,
          _read(target_fd, meta+'/failures.jsonl') as pending,
          (payload/meta/'manifest.jsonl').open('rb') as updates,
          (metadata/'manifest.jsonl').open('xb') as manifest,
          failures.open('xb') as report,
          ExitStack() as files):
        results = _results(updates)
        update = next(results, None)
        folder = mailbox = None
        first = json.loads(next(original, b'{}'))
        if first.get('type') != 'format' or first.get('root') != delta['root']:
            raise ConversionError('Incorrect original manifest')
        manifest.write((json.dumps(first, sort_keys=True)+'\n').encode())

        def finish_folder():
            if mailbox not in changed:
                return
            info = boxes[mailbox]
            if (old.tell() != info['size'] or old.read(1) or digest.hexdigest() != info['sha256']
                    or new.read(1)):
                raise ConversionError(f'Mailbox changed or inconsistent: {mailbox!r}')
            info['size'] = out.tell()
            files.close()
            info['sha256'] = combined.hexdigest()
            with (merged/mailbox).open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != info['sha256']:
                    raise ConversionError(f'Merged mailbox verification failed: {mailbox!r}')

        for line in original:
            record = json.loads(line)
            kind = record['type']
            if kind == 'folder':
                finish_folder()
                folder, mailbox = record['source'], record['mailbox']
                if mailbox in changed:
                    if folder not in folders or paths[folders[folder]] != mailbox:
                        raise ConversionError('Retry folder mapping disagrees with original import')
                    old = files.enter_context(_read(target_fd, mailbox))
                    st = os.fstat(old.fileno())
                    if st.st_nlink != 1:
                        raise ConversionError(f'Hard-linked mailbox: {mailbox!r}')
                    expected[mailbox] = signature(st)
                    digest = hashlib.sha256()
                    combined = hashlib.sha256()
                    new = files.enter_context((payload/mailbox).open('rb'))
                    dest = merged/mailbox
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    out = files.enter_context(dest.open('xb'))
                    os.fchmod(out.fileno(), 0o600)
            elif kind == 'message' and mailbox in changed:
                if record['mailbox'] != mailbox:
                    raise ConversionError('Incorrect original mailbox record')
                _copy_record(old, out, record, combined, digest)
                line = (json.dumps(record, sort_keys=True)+'\n').encode()
            elif kind == 'failed':
                if json.loads(next(pending, b'{}')) != record:
                    raise ConversionError('Original failure report disagrees with manifest')
                if update and update['source'] == record['source']:
                    if folder not in folders or paths[folders[folder]] != mailbox:
                        raise ConversionError('Retry message does not belong to this folder')
                    record = update
                    update = next(results, None)
                    if record['type'] == 'message':
                        if record['mailbox'] != mailbox or mailbox not in changed:
                            raise ConversionError('Incorrect retry mailbox record')
                        _copy_record(new, out, record, combined)
                if record['type'] == 'failed':
                    record['attempt'] = delta['attempt']
                    remaining += 1
                line = (json.dumps(record, sort_keys=True)+'\n').encode()
                if record['type'] == 'failed':
                    report.write(line)
            manifest.write(line)
        finish_folder()
        if pending.read(1) or update is not None or changed != expected.keys():
            raise ConversionError('Retry list does not match pending messages in this import')

    if not remaining:
        failures.unlink()
    summary['failed_messages'] = remaining
    summary['attempt'] = delta['attempt']
    summary['recovered_messages'] = delta['messages']
    for key in ('messages', 'source_bytes', 'skipped_empty'):
        summary[key] = summary.get(key, 0) + delta[key]
    summary['warnings'] += delta['warnings'] - len(delta['folder_renames']) - delta['ignored_files']
    (metadata/'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    marker = 'PARTIAL' if remaining else 'COMPLETE'
    (metadata/marker).write_text(marker.lower()+'\n')
    return summary, expected, snapshot


def prepare_retry(target_fd, stage, meta, delta, paths, folders):
    try:
        return _merge(target_fd, stage, meta, delta, paths, folders)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ConversionError('Invalid original import metadata') from error


def _swap(target_fd, stage, name, expected, swapped, replacements, rollback=False):
    # Hold the mailbox's parent open so a symlink cannot redirect a swap.
    path = Path(name)
    parent = (os.dup(target_fd) if len(path.parts) == 1
              else open_relative(target_fd, str(path.parent), directory=True))
    try:
        staged = str(stage/'merged'/name)
        current = signature(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
        if current != expected:
            raise ConversionError(f'Destination changed during retry publication: {name!r}')
        if not rollback and stat.S_ISREG(expected[2]):
            try:
                os.stat(path.name+'.msf', dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ConversionError(f'Thunderbird index exists for {name!r}. Retry before opening the import.')
        exchange(parent, path.name, parent, staged)
        if rollback:
            swapped.pop()
        else:
            swapped.append(name)
            installed = signature(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
            if installed[:-1] != replacements[name][:-1]:
                raise ConversionError(f'Retry output changed during publication: {name!r}')
            replacements[name] = installed
            # Renaming updates ctime. Check the identity of the displaced item.
            if signature(os.lstat(staged))[:-1] != expected[:-1]:
                raise ConversionError(f'Destination changed during retry publication: {name!r}')
        os.fsync(parent)
        staged_parent = os.open(os.path.dirname(staged), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(staged_parent)
        finally:
            os.close(staged_parent)
    finally:
        os.close(parent)


def publish_retry(target_fd, stage, meta, expected, snapshot, swapped, hook):
    """Swap verified mailboxes, then the metadata. Keep backups until commit."""
    planned = [*expected, meta]
    replacements = {name: signature(os.lstat(stage/'merged'/name)) for name in planned}
    journal = stage/'journal.json'
    journal.write_text(json.dumps(dict(operation='retry', planned=planned,
                                       originals=expected, metadata=snapshot))+'\n')
    with journal.open('rb') as stream:
        os.fsync(stream.fileno())
    stage_fd = os.open(stage, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(stage_fd)
    finally:
        os.close(stage_fd)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        try:
            for name in planned:
                if hook:
                    hook('before_publish', stage/'merged')
                if signature(os.lstat(stage/'merged'/name)) != replacements[name]:
                    raise ConversionError(f'Staged retry output changed: {name!r}')
                if name == meta and _metadata_snapshot(target_fd, meta) != snapshot:
                    raise ConversionError('Import metadata changed during retry')
                _swap(target_fd, stage, name, expected.get(name, snapshot['']), swapped, replacements)
        except BaseException:
            while swapped:
                name = swapped[-1]
                _swap(target_fd, stage, name, replacements[name], swapped, replacements, rollback=True)
            raise
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
