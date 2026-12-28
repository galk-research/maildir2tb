"""Read-only inventory. SQLite keeps message inventories off the Python heap."""
import json
import os
import re
import sqlite3
import stat
import unicodedata
from pathlib import Path, PurePosixPath
from .safety import ConversionError, open_dir, open_relative, signature


def safe_name(name):
    name = name.replace(':', '--')
    if (not name or name.startswith('.') or name.endswith((' ', '.')) or
        any(ord(c) < 32 or ord(c) == 127 or c in '/\\:*?"<>|' or 0xD800 <= ord(c) <= 0xDFFF for c in name) or
        name.casefold().endswith(('.sbd', '.msf', '.mozmsgs')) or
        name.casefold() in ('msgfilterrules.dat', 'filterlog.html', 'panacea.dat') or
        re.match(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)', name, re.I) or
        len(name.encode('utf-8')) > 180):
        raise ConversionError(f'Unsupported Thunderbird folder name: {name!r}')
    return name


def canonical(name):
    return unicodedata.normalize('NFC', name).casefold()


def scan(root_fd, database, retry=None):
    db = sqlite3.connect(database)
    try:
        db.execute('CREATE TABLE entries(path TEXT PRIMARY KEY, kind TEXT, sig TEXT)')
        db.execute('CREATE TABLE folders(path TEXT PRIMARY KEY, logical TEXT)')
        db.execute('CREATE TABLE messages(path TEXT PRIMARY KEY, folder TEXT, state TEXT, flags TEXT)')
        db.execute('INSERT INTO entries VALUES (?, ?, ?)', ('', 'd', json.dumps(signature(os.fstat(root_fd)))))
        attempt = 0
        if retry is None:
            _inventory(root_fd, db)
        else:
            attempt = _retry_inventory(root_fd, db, Path(retry))
        folders = _classify(db)
        return db, folders, attempt
    except BaseException:
        db.close()
        raise


def _retry_inventory(root_fd, db, report):
    """Build a sparse inventory without enumerating unrelated mail."""
    parent = open_dir(report.parent)
    try:
        report_fd = open_relative(parent, report.name)
    finally:
        os.close(parent)

    def add(path, directory=False):
        fd = open_relative(root_fd, path, directory=directory)
        try:
            sig = signature(os.fstat(fd))
        finally:
            os.close(fd)
        db.execute('INSERT INTO entries VALUES (?, ?, ?)',
                   (path, 'd' if directory else 'f', json.dumps(sig)))

    attempt = None
    folders = set()
    with os.fdopen(report_fd, 'rb') as stream:
        before = signature(os.fstat(report_fd))
        number = 0
        while line := stream.readline(65537):
            number += 1
            try:
                if len(line) > 65536:
                    raise ValueError('record too long')
                item = json.loads(line.decode('utf-8'))
                if not isinstance(item, dict) or item.get('type') != 'failed':
                    raise ValueError('expected a failed message record')
                path = item.get('source')
                if not isinstance(path, str) or '\0' in path:
                    raise ValueError('invalid source path')
                path.encode('utf-8')
                parts = path.split('/')
                if (len(parts) < 2 or parts[-2] not in ('cur', 'new')
                        or any(p in ('', '.', '..') for p in parts)
                        or any(p in ('cur', 'new', 'tmp') for p in parts[:-2])):
                    raise ValueError('expected a relative cur/new message path')
                n = item.get('attempt')
                if type(n) is not int or n < 0 or attempt not in (None, n):
                    raise ValueError('invalid or inconsistent attempt number')
                attempt = n
                folder = '/'.join(parts[:-2])
                if folder not in folders:
                    folders.add(folder)
                    prefix = folder + '/' if folder else ''
                    if folder:
                        add(folder, directory=True)
                    for child in ('cur', 'new', 'tmp'):
                        add(prefix + child, directory=True)
                    try:
                        add(prefix + 'dovecot-keywords')
                    except FileNotFoundError:
                        pass
                add(path)
            except sqlite3.IntegrityError as error:
                raise ConversionError(f'Duplicate message in retry list at line {number}') from error
            except (ValueError, RecursionError, OSError, ConversionError) as error:
                raise ConversionError(f'Invalid retry list at line {number}: {error}') from error
        if before != signature(os.fstat(report_fd)):
            raise ConversionError('Retry list changed while reading')
    if attempt is None:
        raise ConversionError('Empty retry list')
    return attempt + 1


def _inventory(root_fd, db):
    stack = ['']
    while stack:
        relative = stack.pop()
        fd = os.dup(root_fd) if not relative else open_relative(root_fd, relative, directory=True)
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    path = f'{relative}/{entry.name}'.lstrip('/')
                    # JSON/SQLite and platform-independent naming require valid Unicode paths.
                    if any(0xD800 <= ord(c) <= 0xDFFF for c in path):
                        raise ConversionError(f'Non-Unicode source path: {path!r}')
                    st = entry.stat(follow_symlinks=False)
                    kind = 'd' if stat.S_ISDIR(st.st_mode) else 'f' if stat.S_ISREG(st.st_mode) else 'x'
                    if kind == 'x':
                        raise ConversionError(f'Symlink or special source entry: {path!r}')
                    db.execute('INSERT INTO entries VALUES (?, ?, ?)', (path, kind, json.dumps(signature(st))))
                    if kind == 'd':
                        stack.append(path)
        finally:
            os.close(fd)


def _classify(db):
    # Directories with any delivery component must have the complete trio.
    candidates = set()
    for (path,) in db.execute("SELECT path FROM entries WHERE kind='d'"):
        if PurePosixPath(path).name in ('cur', 'new', 'tmp'):
            candidates.add('' if '/' not in path else str(PurePosixPath(path).parent))
    folders = {}
    logical_seen = set()
    for folder in sorted(candidates):
        for component in ('cur', 'new', 'tmp'):
            path = '/'.join(filter(None, (folder, component)))
            row = db.execute('SELECT kind FROM entries WHERE path=?', (path,)).fetchone()
            if row != ('d',):
                raise ConversionError(f'Incomplete Maildir: {folder or "."!r}; missing {component}')
        parts = PurePosixPath(folder).parts
        if any(p in ('cur', 'new', 'tmp') for p in parts):
            raise ConversionError(f'Nested mailbox inside a delivery directory: {folder!r}')
        if parts and parts[0].startswith('.'):
            if len(parts) != 1:
                raise ConversionError(f'Mixed Maildir++/physical nesting: {folder!r}')
            logical = tuple(parts[0][1:].split('.'))
        else:
            logical = parts
        for part in logical:
            safe_name(part)
        if logical in logical_seen:
            raise ConversionError(f'Duplicate folder mapping: {folder!r}')
        logical_seen.add(logical)
        folders[folder] = logical
        db.execute('INSERT INTO folders VALUES (?, ?)', (folder, json.dumps(logical)))
        for state in ('cur', 'new'):
            prefix = '/'.join(filter(None, (folder, state))) + '/'
            for path, kind in db.execute('SELECT path, kind FROM entries WHERE path>=? AND path<?', (prefix, prefix[:-1]+'0')):
                name = path[len(prefix):]
                if kind != 'f' or '/' in name:
                    raise ConversionError(f'Non-message entry in delivery directory: {path!r}')
                flags = name.rsplit(':2,', 1)[1].split(',', 1)[0] if ':2,' in name else ''
                if ':' in name and ':2,' not in name:
                    raise ConversionError(f'Unsupported Maildir info suffix: {path!r}')
                db.execute('INSERT INTO messages VALUES (?, ?, ?, ?)', (path, folder, state, flags))
    if not folders:
        raise ConversionError('No complete Maildir found')
    db.execute("CREATE INDEX messages_by_folder ON messages(folder,path)")
    db.commit()
    return folders


def verify_source(root_fd, db):
    for path, kind, expected in db.execute('SELECT path, kind, sig FROM entries ORDER BY path'):
        fd = os.dup(root_fd) if not path else open_relative(root_fd, path, directory=kind == 'd')
        try:
            if list(signature(os.fstat(fd))) != json.loads(expected):
                raise ConversionError(f'Source changed during conversion: {path or "."!r}')
        finally:
            os.close(fd)


def mappings(folders, root_name):
    logicals = {()}
    for logical in folders.values():
        for i in range(1, len(logical) + 1):
            logicals.add(logical[:i])
    paths = {}
    seen = {}
    for logical in sorted(logicals):
        components = tuple(safe_name(p) for p in (root_name,) + logical)
        path = '/'.join(p + '.sbd' for p in components[:-1])
        path = '/'.join(filter(None, (path, components[-1])))
        key = canonical(path)
        if key in seen and seen[key] != logical:
            raise ConversionError(f'Folder name collision: {logical!r} and {seen[key]!r}')
        seen[key] = logical
        paths[logical] = path
    return paths
