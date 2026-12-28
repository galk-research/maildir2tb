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
.venv/bin/maildir2tb /path/to/Maildir /path/to/output
```

Or run from this checkout:

```sh
python3 -m maildir2tb /path/to/Maildir /path/to/output
```

The command takes two positional arguments. Use `--retry FILE` to process
[previously skipped messages](#retrying-skipped-messages). The original
draft `maildir2tb.sh` is for reference only.

Close Thunderbird before writing its local storage. Stop source mail delivery
and other mail clients, or use a stable filesystem snapshot. The tool detects
many concurrent changes but does not provide a snapshot of a live mail server.

The target is a directory containing mailbox files, not a Thunderbird profile
root. Its parent must exist. Both a new directory and an existing Local Folders
or `.sbd` directory are supported. A normal conversion refuses existing
output names. Only an explicit retry can update a matching partial import.
Use physical paths because symlink components are rejected.

## Folder layout

For source `/backup/Maildir`, root messages become `output/Maildir`. Source
`.Projects.Client` (Maildir++) or `Projects/Client` (physical nesting) becomes
`output/Maildir.sbd/Projects.sbd/Client`, with an empty `Projects` parent mailbox
if needed. Empty Maildirs are preserved. A container of multiple Maildirs is
also accepted. Ambiguous mappings, case/Unicode-normalization collisions, and
unsafe Thunderbird folder names fail before publication. Colons (`:`) are
converted to `--` in destination names, with CLI warnings and a mapping in
`summary.json`. Collisions after replacement are rejected. Source names never change.

Every Maildir must contain `cur`, `new`, and `tmp`. Only nonempty regular files
directly in `cur` and `new` are messages. The converter skips zero-byte files
on both normal runs and retries, counting them under `skipped_empty` without
warnings or retry entries. Messages with valid headers and an empty body
still convert. `tmp` files are excluded and counted separately. Symlinks,
special files and unsupported layouts stop conversion. Message format errors
skip the affected messages and produce a nonzero exit after publication.

For a staged import, close Thunderbird and copy the generated `Maildir` mailbox,
its `Maildir.sbd` directory (when present), and `.maildir2tb-Maildir` metadata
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
- A leading legacy mbox `From ...` envelope in a Maildir message is removed
  from the output header block and preserved verbatim in the manifest. The
  converter writes one fresh envelope. It recognizes envelopes that wrap
  before the sender address or partway through a display name, with the
  timestamp on an indented second line. The first header can follow a
  date without a time, including forms like `8 Aug  2010Received:`,
  or start on the next line. The converter
  recognizes joined headers by field-name syntax, including custom fields,
  and keeps their continuation lines. See the
  [supported envelope formats](docs/format.md#legacy-envelopes-and-destination-renaming-2026-12-28).
- Other headers and MIME/body bytes remain intact after reversing mboxrd quoting
  and recorded boundary padding. Date headers remain unchanged; source mtime
  supplies the envelope timestamp. The converter rejects header blocks
  larger than 1 MiB. It streams bodies and
  arbitrarily long body lines.

The hidden `.maildir2tb-NAME` directory contains a versioned JSONL manifest,
summary, and a `COMPLETE` or `PARTIAL` marker. Keep the failure list from a
partial import until you have recovered the skipped messages.
The manifest records source hashes, original
header bytes, offsets, body lengths, flags, dates, and exclusions. It contains
private mail metadata. Keep it as securely as the mailboxes.

After a successful, verified conversion, you can safely remove the hidden directory without affecting Thunderbird. You will lose the conversion audit trail and the ability to reconstruct original message bytes from the converted output alone.

### Missing blank line before the message body

**Headers only.** If a file ends after one or more valid headers, the
converter imports it as a message with an empty body. The last header can
end with LF, CRLF, or no newline. The converter adds the missing line
ending and blank separator as needed in the output. Files previously
skipped for this reason can be [retried](#retrying-skipped-messages)
without editing them. Zero-byte files are still skipped.

**Body heading mixed into the headers.**
Some report generators put the first line of the body directly after the
headers. In this example, the spaces in `Gazebo Test Report:` make it an
invalid header field name.

**Source message**

```text
Subject: Nightly tests
Gazebo Test Report:

All tests passed.
```

**Converted message** (excerpt)

```text
Subject: Nightly tests

Gazebo Test Report:

All tests passed.
```

The converter inserts a blank line above the heading in the output and
keeps the original blank line below it. The source stays unchanged.

This rule applies to any invalid field on the **last line before the first
blank line**, including a line without a colon. A valid field such as
`Report: results` stays in the headers. A line starting with a space or tab
continues the preceding field. An earlier invalid line or a continuation
without a preceding field causes the converter to skip that message.

Each insertion adds one warning to `summary.json`. To identify affected
messages, look for `"inserted_separator": true` in
`.maildir2tb-NAME/manifest.jsonl`. See the
[format notes](docs/format.md#inserted-headerbody-separator) for how the
converter verifies the original bytes.

## Retrying skipped messages

If a nonempty message has malformed headers, a header block over 1 MiB, or
unseparated body text it cannot recover, the converter prints its relative
path and error on stderr and continues. For example, `Header continuation
without a field` means a line starts with a space or tab before any field
that it could continue. Check for accidental indentation, a missing field,
or an unrecognized wrapped envelope in a working copy. If a previous run
skipped messages with wrapped envelopes, try the existing failure list with
the updated converter before editing copies.

| Exit | Result |
| --- | --- |
| 0 | All selected messages were converted. The import has a `COMPLETE` marker. |
| 3 | Verified mail was published with a `PARTIAL` marker. Check `failures.jsonl` for skipped messages. |
| 1 | A fatal error occurred. Follow the diagnostics before retrying. |

For example, suppose the source is `/backup/Maildir` and the destination
is `/imports`. Each line of `/imports/.maildir2tb-Maildir/failures.jsonl`
is a JSON object. Its `source` is a path relative to the input root and
`error` describes the problem.

1. Copy the listed files to a separate working tree such as
   `/repairs/Maildir`. Preserve their relative paths and filenames. Each
   affected folder needs `cur`, `new`, and `tmp` directories. Copy its
   `dovecot-keywords` file if present. Leave the original archive untouched.
2. Fix the copies and close Thunderbird. Run the following command.

```sh
maildir2tb --retry /imports/.maildir2tb-Maildir/failures.jsonl /repairs/Maildir /imports
```

Use the **same destination** as the original conversion. The retry reads
only the listed source messages and relevant folder metadata. It inserts
recovered messages at their original positions in the original mailboxes.
For example, a message from `.Projects.Client/new` goes into
`/imports/Maildir.sbd/Projects.sbd/Client`. Unaffected mailboxes stay in place.

If messages still fail, repeat the same command. The converter updates
`failures.jsonl` at the same path to contain only unresolved messages.
When none remain, it removes the list and replaces `PARTIAL` with `COMPLETE`.
Stale lists cannot add a message twice. A fresh target produces a standalone
conversion of the listed messages only.

**Retry before opening the import in Thunderbird.** Keep the hidden metadata
directory intact. The converter checks each affected mailbox against the
original checksum and refuses to update a changed mailbox or one with an
existing `.msf` index. Allow free space for temporary copies of affected
mailboxes, the recovered messages and updated metadata.

## Safety and failures

Source/target overlap is rejected. New target trees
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
import. A crash or forced kill can leave staging even before publication.
If neither marker exists, investigate the interrupted publication.

Retries exchange verified mailbox files individually and publish metadata
last. If an exchange fails, the converter attempts to restore the originals.
A crash or failed rollback can leave a mixture of versions. Keep the recovery
directory and its `journal.json` and `merged/` contents until reconciled.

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
