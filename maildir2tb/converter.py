"""Stage, verify and publish complete mailbox trees without clobbering data."""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import tempfile
from .discovery import scan, mappings, safe_name, canonical, verify_source
from .safety import ConversionError, open_dir, open_relative, rename_new, signature
from .writer import MessageFormatError, write_message, CHUNK
from .verify import verify_payload
from .retry import prepare_retry, publish_retry


def dump_line(stream, value):
    stream.write(json.dumps(value, ensure_ascii=True, sort_keys=True) + '\n')


def file_digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        while block := stream.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def keyword_map(root_fd, folder, db):
    relative = '/'.join(filter(None, (folder, 'dovecot-keywords')))
    if not db.execute('SELECT 1 FROM entries WHERE path=? AND kind="f"', (relative,)).fetchone():
        return {}
    with os.fdopen(open_relative(root_fd, relative), 'rb') as src:
        data = src.read(65537)
    if len(data) > 65536:
        raise ConversionError(f'Keyword mapping too large: {relative!r}')
    result = {}
    for line in data.decode('utf-8').splitlines():
        try:
            number, name = line.split(' ', 1)
            index = int(number)
            if not 0 <= index < 26 or chr(97+index) in result:
                raise ValueError()
            result[chr(97+index)] = name
        except ValueError:
            raise ConversionError(f'Malformed keyword mapping: {relative!r}') from None
    return result


def safe_keywords(flags, lookup):
    # Preserve all names in the manifest. Only safe ASCII keyword tokens go in headers.
    result = []
    for flag in flags:
        name = lookup.get(flag)
        if name and name.isascii() and all(33 <= ord(c) <= 126 and c not in '(){}%*"\\' for c in name):
            result.append(name)
    return sorted(set(result))


def check_collisions(target_fd, names):
    present = {canonical(name) for name in os.listdir(target_fd)}
    for name in names:
        if canonical(name) in present:
            raise ConversionError(f'Destination already contains {name!r}; refusing to overwrite')


def fsync_tree(path):
    for directory, _, files in os.walk(path, topdown=False):
        for name in files:
            with open(Path(directory)/name, 'rb') as stream:
                os.fsync(stream.fileno())
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish(src_fd, src, dst_fd, dst, published):
    # Deliver catchable interrupts only after recording a successful rename.
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        rename_new(src_fd, src, dst_fd, dst)
        published.append(dst)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def convert(source, target, *, retry=None, on_failure=None, _hook=None):
    """Convert; hook is internal fault injection for tests, not a CLI option."""
    source = Path(os.path.abspath(source))
    target = Path(os.path.abspath(target))
    resolved_source, resolved_target = source.resolve(), target.resolve()
    if (resolved_source == resolved_target or resolved_source in resolved_target.parents or
            resolved_target in resolved_source.parents):
        raise ConversionError('Source and target must not overlap')
    root_name = safe_name(source.name or 'Imported')
    if retry is not None:
        report_parent = Path(os.path.abspath(retry)).parent
        if report_parent.name.startswith('.maildir2tb-'):
            root_name = safe_name(report_parent.name.removeprefix('.maildir2tb-'))
    if not target.parent.is_dir():
        raise ConversionError('Target parent must already exist')
    root_fd, parent_fd, target_fd = None, None, None
    stage = None
    stage_name = None
    db = None
    published = []
    keep_stage = False
    try:
        root_fd = open_dir(source)
        parent_fd = open_dir(target.parent)
        parent_sig = signature(os.fstat(parent_fd))[:2]
        if target.exists() or target.is_symlink():
            target_fd = open_dir(target)
        # Linux descriptor path anchors staging even if an ancestor is renamed.
        stage = Path(tempfile.mkdtemp(prefix='.maildir2tb-stage-', dir=f'/proc/self/fd/{parent_fd}'))
        stage_name = stage.name
        db, folders, attempt = scan(root_fd, stage/'inventory.sqlite', retry)
        paths = mappings(folders, root_name)
        folder_renames = [dict(source="/".join((source.name,) + logical), destination=relative)
                          for logical, relative in paths.items()
                          if ":" in source.name or any(":" in part for part in logical)]
        meta_name = '.maildir2tb-' + root_name
        names = [root_name, root_name+'.sbd', root_name+'.msf', meta_name]
        merging = bool(attempt and target_fd is not None and meta_name in os.listdir(target_fd))
        if merging:
            fcntl.flock(target_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif target_fd is not None:
            check_collisions(target_fd, names)
        payload = stage/'payload'
        payload.mkdir(mode=0o700)
        metadata = payload/meta_name
        metadata.mkdir(mode=0o700)
        reverse = {logical: folder for folder, logical in folders.items()}
        counts = dict(folders=len(paths), messages=0, failed_messages=0, source_bytes=0,
                      warnings=len(folder_renames), skipped_tmp=0, skipped_empty=0, ignored_files=0)
        for folder in folders:
            prefix = '/'.join(filter(None, (folder, 'tmp'))) + '/'
            counts['skipped_tmp'] += db.execute('SELECT count(*) FROM entries WHERE kind="f" AND path>=? AND path<?', (prefix, prefix[:-1]+'0')).fetchone()[0]
        mailboxes = []
        report = metadata/'failures.jsonl'
        with (open(metadata/'manifest.jsonl', 'w', encoding='utf-8') as manifest,
              open(report, 'x', encoding='utf-8') as failures):
            dump_line(manifest, dict(type='format', version=1, source=str(source), root=root_name,
                                     deletion_policy='retain-visible', draft_policy='manifest-only'))
            for logical, relative in paths.items():
                destination = payload/relative
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                folder = reverse.get(logical)
                lookup = keyword_map(root_fd, folder, db) if folder is not None else {}
                dump_line(manifest, dict(type='folder', source=folder, logical=logical, mailbox=relative, keywords=lookup))
                with open(destination, 'xb') as out:
                    os.chmod(destination, 0o600)
                    if folder is not None:
                        rows = db.execute('SELECT m.path,m.state,m.flags,e.sig FROM messages m JOIN entries e ON m.path=e.path WHERE m.folder=? ORDER BY m.path', (folder,))
                        for path, state, flags, expected in rows:
                            with os.fdopen(open_relative(root_fd, path), 'rb') as src:
                                st = os.fstat(src.fileno())
                                if list(signature(st)) != json.loads(expected):
                                    raise ConversionError(f'Source changed: {path!r}')
                                if st.st_size == 0:
                                    dump_line(manifest, dict(type='excluded', source=path, reason='empty'))
                                    counts['skipped_empty'] += 1
                                    continue
                                start = out.tell()
                                try:
                                    record = write_message(src, out, flags, safe_keywords(flags, lookup))
                                except MessageFormatError as error:
                                    if out.tell() != start:
                                        raise ConversionError('Message error after mailbox write') from error
                                    failed = dict(type='failed', source=path, error=str(error), attempt=attempt)
                                    dump_line(failures, failed)
                                    dump_line(manifest, failed)
                                    counts['failed_messages'] += 1
                                    if on_failure:
                                        on_failure(path, str(error))
                                    continue
                                except ConversionError as error:
                                    raise ConversionError(f'{path!r}: {error}') from error
                            unsupported = ''.join(c for c in flags if c not in 'SRFP')
                            warnings = []
                            if record['inserted_separator']:
                                if record['body_size'] == 0:
                                    warnings.append('inserted blank line after headers at end of file for empty body')
                                else:
                                    warnings.append('inserted blank line before malformed final header line treated as body')
                            if record['source_envelope']:
                                warnings.append('legacy leading mbox envelope preserved in manifest')
                            if unsupported:
                                warnings.append('flags preserved in manifest; native semantics may differ')
                            if 'P' in flags:
                                warnings.append('passed mapped to forwarded')
                            record.update(type='message', source=path, state=state, mailbox=relative,
                                          keywords={c: lookup.get(c) for c in flags if c.islower()}, warnings=warnings)
                            dump_line(manifest, record)
                            counts['messages'] += 1
                            counts['source_bytes'] += record['source_size']
                            counts['warnings'] += len(warnings)
                mailboxes.append(dict(path=relative, sha256=file_digest(destination), size=destination.stat().st_size))
            # Inventory ignored files without storing email contents in logs.
            for (path,) in db.execute('SELECT path FROM entries WHERE kind="f" AND path NOT IN (SELECT path FROM messages) ORDER BY path'):
                dump_line(manifest, dict(type='excluded', source=path))
                counts['ignored_files'] += 1
        counts['ignored_files'] -= counts['skipped_tmp']
        counts['warnings'] += counts['ignored_files']
        if not counts['failed_messages']:
            report.unlink()
        summary = dict(version=1, **counts, root=root_name, attempt=attempt,
                       mailboxes=mailboxes, folder_renames=folder_renames,
                       limitations=['draft/deleted state retained in manifest', 'no profile tag definitions',
                                    'new-mail indicator not persisted'])
        (metadata/'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
        if _hook:
            _hook('staged', payload)
        # A second read detects staged-file damage; semantic round trips are covered
        # independently by the mboxrd/Thunderbird integration tests.
        for item in mailboxes:
            if file_digest(payload/item['path']) != item['sha256']:
                raise ConversionError(f'Staged mailbox verification failed: {item["path"]!r}')
        verify_payload(payload, metadata)
        if merging:
            summary, expected_boxes, original_meta = prepare_retry(
                target_fd, stage, meta_name, summary, paths, folders)
        verify_source(root_fd, db)
        fsync_tree(stage/'merged' if merging else payload)
        db.close()
        db = None
        if signature(os.stat(target.parent, follow_symlinks=False))[:2] != parent_sig:
            raise ConversionError('Target parent changed during conversion')
        if target_fd is not None:
            if signature(os.stat(target, follow_symlinks=False))[:2] != signature(os.fstat(target_fd))[:2]:
                raise ConversionError('Target changed during conversion')
            if merging:
                publish_retry(target_fd, stage, meta_name, expected_boxes, original_meta, published, _hook)
                return summary
            check_collisions(target_fd, names)
        stage_fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        payload_fd = os.open(payload, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if target_fd is None:
                if _hook:
                    _hook('before_publish', payload)
                journal = stage/'journal.json'
                journal.write_text(json.dumps(dict(target=str(target), planned=[target.name], published=[], next=target.name))+'\n')
                with journal.open('rb') as stream:
                    os.fsync(stream.fileno())
                os.fsync(stage_fd)
                publish(stage_fd, 'payload', parent_fd, target.name, published)
                os.fsync(parent_fd)
            else:
                order = [name for name in (root_name+'.sbd', meta_name, root_name) if (payload/name).exists()]
                journal = stage/'journal.json'
                for name in order:
                    journal.write_text(json.dumps(dict(target=str(target), planned=order, published=published, next=name))+'\n')
                    with journal.open('rb') as stream:
                        os.fsync(stream.fileno())
                    os.fsync(stage_fd)
                    if _hook:
                        _hook('before_publish', payload)
                    publish(payload_fd, name, target_fd, name, published)
                    os.fsync(target_fd)
            # Both markers identify verified publication. PARTIAL requires a retry.
            # Use anchored fd for the existing-target case as well.
            final_fd = target_fd if target_fd is not None else os.open(target.name, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=parent_fd)
            try:
                meta_fd = os.open(meta_name, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=final_fd)
                try:
                    marker = 'PARTIAL' if counts['failed_messages'] else 'COMPLETE'
                    fd = os.open(marker, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600, dir_fd=meta_fd)
                    os.write(fd, (marker.lower() + '\n').encode('ascii'))
                    os.fsync(fd)
                    os.close(fd)
                    os.fsync(meta_fd)
                finally:
                    os.close(meta_fd)
            finally:
                if final_fd != target_fd:
                    os.close(final_fd)
        finally:
            os.close(stage_fd)
            os.close(payload_fd)
        return summary
    except BaseException as error:
        if published:
            keep_stage = True
            recovery = target.parent/(stage_name or '')
            raise ConversionError(f'Publication incomplete; published {published!r}. Recovery data: {recovery}. Original error: {error}') from error
        raise
    finally:
        if db is not None:
            db.close()
        if stage is not None and not keep_stage:
            shutil.rmtree(stage)
        for fd in (target_fd, parent_fd, root_fd):
            if fd is not None:
                os.close(fd)
