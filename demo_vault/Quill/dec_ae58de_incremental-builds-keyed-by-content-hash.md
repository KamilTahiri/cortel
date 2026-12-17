---
id: dec_ae58de
title: Incremental builds keyed by content hash
type: decision
project: Quill
status: active
created: '2026-11-02T11:00:00Z'
updated: '2026-11-02T11:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
- wf_dce6ea
tags:
- performance
- cache
source_ref:
- src/build/cache.ts
summary: Every stage caches its output under a hash of its inputs, so unchanged pages are never re-rendered.
---

**Why:** a 2,000-page site took 90 s to build; now about 4 s after one edit.
