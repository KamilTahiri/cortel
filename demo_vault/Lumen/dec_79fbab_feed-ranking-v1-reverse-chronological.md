---
id: dec_79fbab
title: 'Feed ranking v1: reverse-chronological'
type: decision
project: Lumen
status: superseded
created: '2026-06-10T11:00:00Z'
updated: '2026-07-22T10:00:00Z'
supersedes: null
superseded_by: dec_8c45ee
relates_to:
- arch_0d1044
tags:
- feed
- ranking
source_ref:
- services/feed/query.go
summary: The first feed is simply newest-first posts from followed accounts, paginated by keyset on (created_at, id).
---

**Why:** ship the beta quickly; ranking needs engagement data we do not have yet.

Keyset pagination instead of OFFSET keeps deep scrolls fast.
