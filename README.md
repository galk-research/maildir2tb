# maildir2tb

Convert a standard Maildir tree into Thunderbird local mboxrd folders, preserving
hierarchy, message bytes, and supported message flags. Source mail is opened only
for reading. Thunderbird's Maildir backend is not used.

## Install and run

Requires **Python 3.11+ on Linux**, `/proc`, and a filesystem supporting
`renameat2(RENAME_NOREPLACE)`. There are no runtime package dependencies.

```sh
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/maildir2tb-mbox /path/to/Maildir /path/to/output
```

Or run from this checkout:

```sh
python3 -m maildir2tb_mbox /path/to/Maildir /path/to/output
```

The command takes exactly two positional arguments. `--help` and `--version`
are also available. The original draft `maildir2tb-mbox.sh` is retained for
reference; use the Python command above.

Close Thunderbird before writing its local storage. Stop source mail delivery
and other mail clients, or use a stable filesystem snapshot. The tool detects
many concurrent changes but does not provide a snapshot of a live mail server.

The target is a directory containing mailbox files, not a Thunderbird profile
root. Its parent must exist. Both a new directory and an existing Local Folders
or `.sbd` directory are supported. Existing names are never overwritten or
merged. Paths with symlink components are rejected; use their physical paths.

## Folder layout

For source `/backup/Maildir`, root messages become `output/Maildir`. Source
`.Projects.Client` (Maildir++) or `Projects/Client` (physical nesting) becomes
`output/Maildir.sbd/Projects.sbd/Client`, with an empty `Projects` parent mailbox
if needed. Empty Maildirs are preserved. A container of multiple Maildirs is
also accepted. Ambiguous mappings, case/Unicode-normalization collisions, and
unsafe Thunderbird folder names fail before publication.

Every Maildir must contain `cur`, `new`, and `tmp`. Only direct regular files in
`cur` and `new` are messages. `tmp` files are excluded and counted. Symlinks,
special files, malformed messages, and unsupported layouts cause a nonzero exit.

For a staged import, close Thunderbird and copy the generated `Maildir` mailbox,
its `Maildir.sbd` directory (when present), and `.maildir2tb-mbox-Maildir` metadata
directory together into Local Folders, checking for collisions first. Thunderbird
creates its own `.msf` indexes. No account or profile settings are changed.

## Status and fidelity

- Seen/read (`S`), replied (`R`), starred (`F`), and passed (`P`, mapped to
  forwarded) become Thunderbird status headers. Without `S`, a message is unread.
- Draft (`D`) and trashed (`T`) flags are retained in the manifest. Messages stay
  visible in their original folder; they are never marked expunged. Native draft
  or deleted UI behavior is not reproduced.
- `new`/`cur` provenance and all raw flags are recorded. Thunderbird's transient
  new-mail indicator is not persisted.
- Dovecot keyword letters are resolved through each folder's `dovecot-keywords`.
  Safe ASCII tokens become `X-Mozilla-Keys`. Original names and unknown flags are
  retained in the manifest. Profile tag labels/colors are not configured.
- Existing Mozilla status/keys, legacy `Status`/`X-Status`, and `Content-Length`
  headers are replaced or removed only in output. Original headers are recorded.
- Other headers and MIME/body bytes remain intact after reversing mboxrd quoting
  and recorded boundary padding. Date headers remain unchanged; source mtime
  supplies the envelope timestamp. Malformed headers or header blocks above
  1 MiB are rejected. Bodies and arbitrarily long body lines are streamed.

The hidden `.maildir2tb-mbox-NAME` directory contains a versioned JSONL manifest,
summary, and `COMPLETE` marker. The manifest records source hashes, original
header bytes, offsets, body lengths, flags, dates, and exclusions. It contains
private mail metadata: keep it as securely as the mailboxes. Summary warnings
include non-native status mappings and excluded metadata files.

## Safety and failures

Source/target overlap and existing output names are rejected. New target trees
are published atomically without replacement. Publication into an existing
folder is journaled but cannot be globally atomic: children and metadata are
published before the root mailbox. Files are synced before success is reported.

On failure before publication, staging is removed and the target is untouched.
On partial publication, the command reports published paths and leaves a private
`.maildir2tb-stage-*` recovery directory beside the target. It contains
`journal.json` and any unpublished payload. Keep Thunderbird closed; inspect the
journal and preserve these files. Do not rerun into the same conflicting paths.
Recover into a fresh target or manually reconcile only this import's paths; the
converter does not automatically delete published mail or resume an interrupted
import. A crash or forced kill can leave staging even before publication. A
missing `COMPLETE` marker means the import must be investigated.

Ordinary reads can update source access times. Source contents, names, modes,
and modification times are not changed. Output uses private directories and
mailbox permissions. Standalone staging is preferable if you cannot ensure that
Thunderbird is closed; the tool cannot reliably detect every active profile.

## Verification and benchmarks

```sh
python3 -m pytest -q
python3 scripts/thunderbird_check.py
python3 scripts/benchmark.py
```

Tests require pytest and Git. The opt-in Thunderbird check requires the
`thunderbird` executable and launches only a disposable headless profile. It does
not access your normal profile. The benchmark creates and deletes synthetic mail
under the system temporary directory and writes results to `docs/benchmark.json`.

See [format and compatibility notes](docs/format.md),
[benchmark results](docs/BENCHMARK.md), and the original [development plan](PLAN.md).
