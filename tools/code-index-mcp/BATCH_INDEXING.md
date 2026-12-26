# Bounded full indexing

This is a local adaptation of [Regsorm/code-index-mcp 0e4583b](https://github.com/Regsorm/code-index-mcp/commit/0e4583b7efab5baef468e5651bcafce1a61fbea4) for the vendored 0.45.0 tree. The partitioner and BSL collector lifecycle derive from that patch. Copyright (c) 2026 Regsorm. Distributed under the terms in [LICENSE](LICENSE) (MIT).

Set `chunk_budget_bytes` in the project's `.code-index/config.json` to bound source bytes scheduled for a parallel parse. The default is 33554432. Zero is clamped to one byte. Each batch also has a 2048 file limit. A file larger than the budget runs by itself. The budget uses sizes seen during traversal. Concurrent changes can alter actual bytes read. SQLite transaction size remains a separate setting (`batch_size`).

Only file metadata and paths are collected for the whole traversal. Source buffers, parsed files and the BSL collector's Rust vectors are released per batch. The SQLite database, temporary staging tables, graph construction, individual large files and parser allocations still need memory. Use `"storage_mode":"disk"` to avoid keeping the whole database in RAM.

The CLI and daemon persist an unfinished marker before writing to a disk database. They clear it after the core pass, stale-file removal, FTS rebuild where needed, and processor extras succeed. A failed run must be followed by another indexing run. The next writer replays all eligible files, including those with unchanged size and timestamps. This restores connection-local staging and handles edits and deletions made between attempts. The read-only preflight for `serve --path` rejects an unfinished index. For an in-memory run, only the completed snapshot is backed up.

The marker protects initial indexing. It does not make arbitrary direct SQLite reads atomic or provide a transaction across filesystem watcher events. Ordinary incremental startup still uses size and mtime. Force a rebuild if both are preserved by external edits.
