---
id: bug_7a86fc
title: Upload workers processed retried jobs twice
type: bugfix
project: Lumen
status: active
created: '2026-06-28T18:00:00Z'
updated: '2026-06-28T18:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- dec_2a3f7c
- arch_0d1044
tags:
- queue
- workers
source_ref:
- services/uploads/worker.go:88
summary: A job outliving the queue's 30 s visibility timeout was redelivered while still running; jobs now extend their lease.
---

**Root cause:** large HEIC files took 40+ s; the queue redelivered them to a second worker.

**Fix:** a heartbeat extends the lease every 10 s, and thumbnail writes are idempotent (keyed by content hash).
