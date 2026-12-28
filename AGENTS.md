# Project guidance

## Protected local mail archive

`Maildir/` is the user's real mail archive, approximately 80 GB. **NEVER modify
anything in this tree.** Never run cleanup, repair, rename, chmod, timestamp
restoration, or write-capable mailbox APIs against it. Never commit its contents.
Use read-only access (with no-atime reads when supported) and place all samples,
temporary files, reports, and converted output outside `Maildir/`.
For limited tests, copy only the requested number of messages to a separate
sample and convert that copy. `tb-converted/` is the designated test output;
its real message contents and manifests must not be committed either.
Keep both trees out of routine searches, test discovery, and staging. The
manifest contains original message headers even when encoded as base64.

## Working from this checkout

- Use Python 3.11+ on Linux with `/proc` and filesystem support for
  `renameat2(RENAME_NOREPLACE)`. The converter uses only the standard library.
- Run `python3 -m maildir2tb --help` from the repository root. Both the module
  and the installed command call `maildir2tb/cli.py`. The draft
  `maildir2tb.sh` can truncate existing files and is for reference only.
- In `maildir2tb/`, `discovery.py` inventories the source in SQLite and maps
  folder names. `safety.py` handles descriptor-relative opens and safe renames.
  `converter.py` coordinates staging, manifest creation, and publication.
- For mboxrd or flag changes, read `docs/format.md` and check both the encoder
  in `writer.py` and the read-back checks in `verify.py`. Keep the format
  notes and synthetic round-trip tests in sync with any changes.

## Purpose and interface

Build a command-line tool that bulk converts a Maildir tree into Thunderbird
local, mbox-based mail folders. The command accepts exactly two positional
arguments:

```text
maildir2tb SOURCE_MAILDIR TARGET_THUNDERBIRD_FOLDER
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

Run `python3 -m pytest -q tests/` from the repository root with pytest and Git
installed. `tests/test_conversion.py` builds fixtures under `tmp_path` and uses
`git mailsplit` as an independent mboxrd reader. Use the existing `_hook` in
`convert()` to simulate failures during staging or publication.

Two optional checks write reports. `python3 scripts/thunderbird_check.py`
launches a disposable headless Thunderbird profile and rewrites
`docs/thunderbird-validation.json`. `python3 scripts/benchmark.py` benchmarks
synthetic mail and rewrites `docs/benchmark.json` unless given `--output PATH`.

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
