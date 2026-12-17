---
id: bug_17fe43
title: Consumer lag spiked on a hot partition key
type: bugfix
project: Tidepool
status: active
created: '2026-09-28T14:00:00Z'
updated: '2026-09-28T14:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
tags:
- kafka
- performance
source_ref:
- collector/producer.go:44
summary: Keying Kafka messages by account id sent one huge tenant to a single partition; we now key by session id.
---

**Root cause:** one enterprise account produced 30% of traffic, all on partition 7.

**Fix:** key by session id (ordering per session is all we need) and alert on per-partition lag.
