# Project guidance

## Purpose and interface

Build a command-line tool that bulk converts a Maildir tree into Thunderbird
local, mbox-based mail folders. The command accepts exactly two positional
arguments:

```text
maildir2tb-mbox SOURCE_MAILDIR TARGET_THUNDERBIRD_FOLDER
```

`SOURCE_MAILDIR` is the root of the input tree. `TARGET_THUNDERBIRD_FOLDER` is
the destination for the generated Thunderbird local folders, not a profile to
discover or modify automatically. Recursively convert all messages and mail
folders, preserving their logical hierarchy, including empty folders and
messages stored directly in the source root.

## Non-negotiable source protection

- Treat the source as read-only. Never move, rename, delete, rewrite, mark, or
  repair source messages or directories. Do not create locks, indexes, caches,
  or temporary files inside the source.
- Open source files only for reading. Ordinary reads may update filesystem
  access times; do not promise unchanged access times without explicit support.
- Resolve and validate paths before writing. Reject identical or overlapping
  source and target trees, including overlaps hidden by symbolic links.
- Do not follow source symbolic links by default. Report unsupported entries;
  prevent traversal outside the source and directory cycles.
- Keep all generated data and temporary output outside the source tree.

## Conversion requirements

- Read messages from Maildir `cur` and `new`. Treat `tmp` as transient storage,
  not delivered mail, and report any skipped entries there.
- Support standard nested Maildir folders and Maildir++ folder naming. Document
  how each maps to Thunderbird folders; detect ambiguous mappings and name
  collisions before overwriting anything.
- Preserve message content, headers, attachments, and dates as faithfully as
  possible. Work with message bytes; avoid unnecessary parsing and serialization
  that could change MIME content, encodings, or line endings.
- Write Thunderbird-compatible mbox files and `.sbd` directories for nested
  folders. Apply the correct mbox separator and body escaping rules. Verify
  format details against authoritative documentation or compatibility fixtures
  before implementing them.
- Preserve message state, including read/unread and other representable Maildir
  flags such as replied, flagged, draft, and deleted. Explicitly document and
  test the mapping to Thunderbird metadata, including `X-Mozilla-Status` and
  `X-Mozilla-Status2` where appropriate. Source Maildir state takes precedence
  over stale Thunderbird status headers embedded in a message.
- Do not silently drop messages because they carry a deleted flag. Report flags,
  keywords, and other metadata that cannot be represented faithfully.
- Do not require or fabricate Thunderbird `.msf` index files; Thunderbird can
  build its own indexes from the generated mail folders.

## Destination safety and failures

- Validate input layout, destination paths, and writability before conversion.
- Never silently overwrite or append to existing destination mailboxes. Define
  and document a safe policy for existing output; until one is implemented,
  fail clearly on conflicting paths.
- Use temporary output and atomic publication where practical. Clean up only
  temporary files created by this run. Avoid exposing incomplete mailboxes as
  successful output, and explain any partial results after a failure.
- Do not write mailboxes that Thunderbird is actively using. Document that
  Thunderbird must be closed during conversion into its local folder storage.
- Handle unreadable files, malformed entries, disk exhaustion, and interruption
  with actionable diagnostics and a nonzero exit status. Never silently report
  full success after losing messages or folders.
- Produce a summary of converted folders and messages, skips, warnings, and
  failures. Keep message bodies and sensitive headers out of routine logs.

## Implementation approach

- Keep the implementation focused on this two-path bulk conversion workflow.
  Do not add profile discovery, network access, or source cleanup as implicit
  behavior.
- Follow the language and tooling established by the repository as it evolves.
  Prefer a small dependency footprint and separate traversal, folder mapping,
  status conversion, mailbox writing, and CLI concerns.
- Stream messages and mailboxes rather than loading the entire tree or mailbox
  into memory. Use deterministic traversal for reproducible output.
- Treat paths and message filenames as untrusted data. Do not interpolate them
  into shell commands or allow folder names to escape the destination.
- Preserve unrelated user changes. Update the README when invocation,
  installation, supported layouts, metadata handling, or limitations change.

## Validation

Use synthetic mail fixtures and temporary directories; do not commit real mail.
Meaningful conversion tests should cover:

- Root messages, nested and empty folders, Maildir++ names, Unicode names, and
  folder mapping collisions.
- `cur`, `new`, transient `tmp` entries, and supported flag combinations.
- MIME attachments, non-UTF-8 bytes, varied line endings, and body lines that
  resemble mbox separators.
- Equivalent message counts, content, folder hierarchy, and status after
  conversion, using an independent reader where practical.
- Unchanged source file bytes, names, hierarchy, and modification times after
  both successful conversion and failures.
- Overlapping paths, symbolic links, existing target files, malformed inputs,
  and interrupted or failed writes.

Run checks appropriate to each change. Confirm representative output with
Thunderbird when available; distinguish automated format checks from actual
Thunderbird validation in reports. Document any checks that could not be run.
