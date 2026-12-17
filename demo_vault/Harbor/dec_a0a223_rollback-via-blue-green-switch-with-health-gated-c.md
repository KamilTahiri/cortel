---
id: dec_a0a223
title: Rollback via blue/green switch with health-gated cutover
type: decision
project: Harbor
status: active
created: '2026-08-30T14:00:00Z'
updated: '2026-08-30T14:00:00Z'
supersedes: dec_f81438
superseded_by: null
relates_to:
- arch_ec0f13
- arch_0d1044
tags:
- rollback
- blue-green
source_ref:
- src/rollback.rs
- src/apply.rs
summary: Hosts keep the previous release beside the new one; rollback flips a symlink and reloads, in seconds.
---

**Why:** a 6-minute rollback during a Lumen incident was too slow.

Apply now installs into `releases/<version>`, checks health on a side port, then flips `current`.
