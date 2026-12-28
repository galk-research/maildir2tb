# Performance measurements

Measured 2026-12-27 using Python 3.12.3 on Linux-7.0.0-56-generic-x86_64-with-glibc2.39.
CPU: Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz. Temporary files were on local ext4, with source and target
on the same filesystem. Results are synthetic, warm-cache measurements on a
shared machine, not guarantees for a production mailbox or cold storage.

| Workload | Median time | Observed range (3 runs) | Messages/s | MiB/s | Maximum process RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| 10,000 × 8 KiB | 4.31 s | 4.26–4.37 s | 2,322 | 18.1 | 23.9 MiB |
| 1,000 × 256 KiB | 6.85 s | 6.79–7.45 s | 146 | 36.5 | 21.5 MiB |
| 64 × 4 MiB | 6.55 s | 6.54–6.77 s | 10 | 39.1 | 21.0 MiB |

Each run uses a fresh Python worker and a fresh target. The timed operation
includes directory inventory, SQLite metadata, flag conversion, mboxrd escaping,
JSONL manifests, SHA-256 hashes, staged mailbox reads, reconstruction/hash checks
of source payloads, source stat rechecks, file/directory fsync, and no-clobber
publication. Fixture generation, Python worker startup, and cleanup are excluded.
RSS is the worker's Linux `VmHWM`; it excludes filesystem cache and Thunderbird.

Each corpus spans ten actual Maildirs and nineteen output folders, including
implicit parents. Messages have plain ASCII headers and 65-byte body lines,
with both `From ` and `>From ` lines roughly once per 4 KiB. The small corpus is
78.125 MiB; medium is 250 MiB; large is 256 MiB. This is not a MIME decoding
benchmark: conversion deliberately preserves MIME bytes rather than parsing
attachments. It also is not a worst-case escaping benchmark.

The small-message run demonstrates over 2,300 messages/second with the full
safety pipeline. The larger-message runs reach approximately 37–39 MiB/s while
process RSS stays around 21 MiB. Memory does not scale with message or mailbox
size in these workloads; folder mappings and inventory page caches still have
costs. Millions of folders and multi-gigabyte single messages remain unmeasured.

Early development measurements overlapped other checks and showed substantial
I/O variability, including one 55.9-second large-corpus run. The table contains
a fresh, complete three-run benchmark of the finalized implementation without
overlapping our tests; no samples from that final run were discarded. Other
machine activity and storage characteristics can still change these results.

The earlier formail experiment discarded output and did not preserve status,
write manifests, verify payloads, or sync files, so it is not an equivalent
performance comparison. These results establish this converter's throughput,
not a general Python-versus-C speed claim.

Reproduce with:

```sh
python3 scripts/benchmark.py --repeats 3 --output docs/benchmark.json
```

Raw samples: [benchmark.json](benchmark.json). Chart: [benchmark.html](benchmark.html).
