---
id: dec_71cb4a
title: 'Client search: lazy sharded index on WASM SQLite'
type: decision
project: Quill
status: active
created: '2026-11-18T13:00:00Z'
updated: '2026-11-18T13:00:00Z'
supersedes: dec_6285c3
superseded_by: null
relates_to:
- arch_57e551
- dec_ae58de
tags:
- search
- sqlite
- wasm
source_ref:
- src/build/search.ts
- src/client/search.ts
summary: Search loads a SQLite FTS5 database in WASM and fetches only the pages of it a query touches over HTTP ranges.
---

**Why:** large sites shipped a 6 MB JSON index before the first result appeared.

**Rejected:** a hosted search service (Quill sites must stay fully static).
