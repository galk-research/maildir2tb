# Format and compatibility contract

Version 0.1.0 was last checked on 2026-12-29.

## Storage

One mboxrd file per folder, with no added filename extension. Descendants use
matching `.sbd` directories; empty parent mailboxes are materialized. The import
root uses the source basename. `.msf` files are left to Thunderbird.

The implementation follows the storage and flag references linked in
[PLAN.md](../PLAN.md), particularly Thunderbird's
[folder storage documentation](https://source-docs.thunderbird.net/en/latest/backend/folder_storage.html),
[message flags](https://searchfox.org/comm-central/source/mailnews/base/public/nsMsgMessageFlags.idl),
and [mboxrd implementation discussion](https://bugzilla.mozilla.org/show_bug.cgi?id=1719121).
Source inspection in the plan used comm-central revision `677bc885` (2026-12-26);
actual compatibility results below are for the installed executable.

Envelopes use `From - DDD MMM dd hh:mm:ss yyyy` in UTC, derived from source mtime.
Every message line matching `^>*From ` gains one `>`. Header/body line endings
are retained. One LF follows a message ending in LF; otherwise two LFs are
appended. The manifest records padding and body length to distinguish framing
from original bytes. Payload reconstruction is hash-checked before publication.

Read=0x0001, Replied=0x0002, Marked=0x0004, Forwarded=0x1000. Status2 is currently
zero. No Expunged, Queued, Template, runtime New, or IMAPDeleted bits are emitted.
The root/source header metadata stays in the manifest; this is a deliberate
limitation for states without a safe, verified local representation.

## Manifest version 1

The JSONL stream has `format`, `folder`, `message`, `failed`, and `excluded` record types.
Messages contain the source-relative path, mailbox path, output byte offset and
length, SHA-256 of source bytes, complete original header block as base64, original
body size, boundary padding length, mtime in nanoseconds, raw flags, `new`/`cur`
state, resolved keywords, and warnings. Original headers plus the decoded body
recover the source bytes; manifests are therefore sensitive data. Summary JSON
records counts and mailbox hashes. The final marker is `COMPLETE` when every
selected message converted, or `PARTIAL` when some failed parsing.

Excluded records cover `tmp` and other non-message files. Server indexes, UIDs,
ACLs, quotas and subscriptions are not migrated into Thunderbird behavior.
Their paths are inventoried; the tool does not archive every excluded file's
contents. Preserve the unchanged source when that metadata matters.

Zero-byte files in `cur` and `new` produce an `excluded` record with
`reason` set to `empty`. They count only toward `skipped_empty` and produce
no mbox envelope, warning or retry entry. This also applies when processing
an older failure list that includes empty files.

### Skipped messages and retry lists

The converter detects message format errors before emitting the mbox envelope.
It records each failure in the manifest and in `failures.jsonl` inside the
same metadata directory. This file exists only when messages were skipped.
Each line is a UTF-8 JSON object, for example

```json
{"attempt": 0, "error": "Header continuation without a field", "source": ".Projects/cur/example:2,S", "type": "failed"}
```

The `source` path is relative to the supplied Maildir. JSON escaping preserves
filenames containing newlines. The report contains no message headers or bodies.
Summary counts `messages` and `source_bytes` cover successful messages only.
`failed_messages` counts skipped messages separately from warnings.

The initial import has `attempt` 0. Each retry increments this number and
retains the original import root. Only listed messages, their containing
Maildirs and relevant keyword files enter the retry inventory. The converter
rejects empty lists, duplicate paths, inconsistent attempts, missing files,
symlinks and paths outside the allowed `cur` and `new` locations.
Source changes, filesystem errors and failed verification remain fatal.
See [retry instructions](../README.md#retrying-skipped-messages).

For an existing partial import, each recovered record replaces its matching
`failed` record in manifest order. The converter copies existing mbox records
verbatim, inserts the recovered records, and updates offsets and checksums.
The summary gives cumulative counts and `recovered_messages` for the latest
pass. Unresolved records keep their positions and appear in the updated
`failures.jsonl`. The list disappears after the last failure is resolved.

The converter locks the target directory against concurrent retries. Linux
`renameat2(RENAME_EXCHANGE)` swaps each changed mailbox with a verified staged
copy, then swaps the metadata directory. Each swap is atomic. A multi-file
update can be interrupted. The journal records the planned paths and original
file identities so the original versions can be located on either side of
each exchange. Caught failures trigger rollback in reverse order.

### Inserted header/body separator

After handling a legacy envelope, the reader checks each physical line up
to the first empty LF or CRLF line. A field name must contain one or more
printable ASCII characters other than space or colon, immediately followed
by a colon. A leading space or tab continues an existing field.

If EOF arrives before a blank line, the reader requires at least one valid
header field and accepts its continuations. The writer terminates the last
line if necessary using the preceding line ending (LF by default), then
adds the blank separator. It records `inserted_separator: true`, one warning,
and `body_size: 0`. In this case `source_headers_base64` encodes the entire
original file, excluding any generated bytes. Invalid lines at EOF still
produce a failure record.

When a blank line is present, a malformed final header line can become
the first body line. The writer
inserts CRLF if the preceding header block ends in CRLF and LF otherwise.
It preserves the heading and the empty line after it, applying normal
mboxrd quoting to both the heading and the rest of the body. See the
[before and after example](../README.md#missing-blank-line-before-the-message-body).

| Manifest field | Meaning when a heading was moved into the body |
| --- | --- |
| `inserted_separator` | `true`, with one warning for this insertion. Older records without this field imply `false`. |
| `source_headers_base64` | Original bytes up to the start of the heading, excluding the new blank line. |
| `body_size` | Unquoted byte count from the heading through the end of the source message, including the original blank line. |
| `source_size` and `source_sha256` | Size and hash of the unchanged source message. |

To reconstruct the source, decode `source_headers_base64` and append exactly
`body_size` bytes from the unquoted output body. Omit the generated separator
and trailing mbox padding. The verifier checks the resulting SHA-256 before
publication.

## Validation performed

A synthetic check in Thunderbird 153.9.0 imported two header-only messages
before five ordinary messages. One header block ended with CRLF and the
other had no final newline. Both bodies were empty, and all seven messages
remained distinct after compaction and index reconstruction.

The automated suite covers zero-byte files in normal runs and retries, partial imports,
successive selective retries and unsafe retry paths. The suite covers the separator
rule with LF and CRLF, folded fields, malformed earlier lines, headings that
start with `From `, and reconstruction using Git's independent mboxrd reader.
Other coverage includes mixed LF/CRLF, binary
payloads, MIME attachment bytes, duplicate Message-IDs, huge lines and quote runs,
all combinations of standard Maildir flags, nested/Maildir++ folders, empty and
Unicode folders, filename newlines, source snapshots, collisions, symlinks,
source changes, corruption, interrupted publication, and injected write failures.

The opt-in integration script tested **Thunderbird 153.9.0 ESR on Linux**, using
a disposable headless profile with mbox Local Folders. Thunderbird discovered
the generated root, nested parent and empty/Unicode folders, and ignored the
hidden converter metadata directory. Five root messages reconstructed with
flags `[0, 1, 7, 4096, 0]`, three unread, original Date values, and a `$label1`
keyword. Reading through Thunderbird's message stream preserved `From ` and
`>From ` body lines. Compaction preserved all five messages, including the
manifest-only draft/trashed case. After shutdown, removing only this disposable
profile's indexes and restarting reproduced those results. Raw observations are
in [thunderbird-validation.json](thunderbird-validation.json).

A separate run in a disposable Thunderbird 153.9.0 profile used five synthetic
messages with a missing blank line before a report heading. Thunderbird read
the original subjects and returned the heading as the first body line. The
same checks passed after compaction and index reconstruction. This run is
separate from the saved JSON report and the automated test count.

A separate synthetic retry check in Thunderbird 153.9.0 found the five
original messages and the recovered message in the same root mailbox.
All six remained after compaction and index reconstruction.

## Remaining compatibility limits

This is an initial implementation, not a claim that all plan release gates have
passed. Only the installed ESR version was available for validation; a distinct
current release and other operating systems remain untested. The implementation
currently requires Linux `/proc` and `renameat2`; no Windows/macOS support is
claimed. No native draft UI equivalence, transient-new indicator, custom tag
colors, or server metadata equivalence is claimed. Colons in folder names become `--`, with warnings and collision checks. Other
reserved/unsafe names are rejected rather than automatically encoded. Source and target paths containing
symlink components are rejected. A live source cannot be made consistent by
stat checks; use a stable snapshot or stop writers.

## Legacy envelopes and destination renaming (2026-12-28)

The real archive exposed Maildir files with a leading mbox `From ...` separator.
The parser removes the leading envelope only from generated headers and
preserves its original bytes in `source_headers_base64`. Source hashing includes
the entire envelope. `source_envelope` marks these messages. A manifest warning records
the transformation. Body bytes are retained, with no inferred mbox unquoting.
Folder colons map to `--` for the import root and every descendant.
`folder_renames` in summary JSON
records the paths and the CLI emits warnings. Colliding names fail before
publication.

Some legacy envelopes are joined directly to the first header. The parser
locates the end of the timestamp, then applies the same field-name rule as
for ordinary headers. This works for `Received:`, `Return-path:`, and custom
fields. The field and its continuation lines retain their original bytes,
subject to the usual status and metadata replacements.

An envelope can also span two physical lines. After a leading `From ` line,
the indented second line may begin with an angle-bracketed address or
continue the sender's display name. For a wrapped name, the parser looks
for a number such as the day or year immediately before the clock. A colon
before the clock prevents an indented field like `Subject: ...` from being
mistaken for a wrapped name.

The timestamp can end the line or run directly into a field name, as in
`+0200X-Spam-Flag: YES`. Both forms preserve the first field and any folded
continuations. Ambiguous indented lines remain in the failure report.

When the clock is missing, the parser recognizes a one- or two-digit day,
an English three-letter month and a four-digit year. The weekday is optional.
Spaces or tabs can separate the date components. The field can follow the
year directly or after whitespace. The parser checks the date before looking
for a later clock in the field value. If a clock follows the year, the
parser treats it as part of the timestamp.

With a clock present, the month and weekday can be localized. The parser
handles a trailing four-digit year in traditional
mbox dates, numeric offsets such as `-0700` or `+02:00`, named time zones and
parenthesized zone comments. An abbreviation attached directly to a field
name needs a recognized zone prefix to separate the two reliably. Synthetic
tests cover LF and CRLF, folded fields and non-ASCII month text.

A fresh real-mail sample converted 1,000 messages without folder-name or header
exclusions (699 had legacy envelopes). The source hashes for all 1,000 originals
and recorded source metadata were unchanged. This was a temporary-copy test;
no original archive files were written. Output is kept outside version control.

Replaying the earlier sample-selection sequence reproduced all 2,253 rejected
legacy-envelope messages. All now pass header parsing; the 1,000 messages that
previously passed still pass. This replay read headers only, with no-atime
read-only opens.
