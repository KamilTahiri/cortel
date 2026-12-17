---
id: dec_427e35
title: 'Feed ranking v3: per-user blend of recency and affinity'
type: decision
project: Lumen
status: active
created: '2026-10-14T15:00:00Z'
updated: '2026-10-14T15:00:00Z'
supersedes: dec_8c45ee
superseded_by: null
relates_to:
- arch_0d1044
- dec_6386ba
- bug_7a86fc
- dec_ece908
- arch_211c42
- dec_2a3f7c
- dec_f7cf07
- bug_543b78
- wf_50a3b9
tags:
- feed
- ranking
- personalization
source_ref:
- services/feed/blend.go
- services/feed/weights.json
summary: Each user's feed blends recency, engagement and follow affinity, with weights learned offline from Tidepool rollups.
---

**Why:** v2 favoured already-popular accounts; small creators vanished from feeds.

- affinity = recent likes/comments between the two accounts;
- weights are fitted weekly on the Tidepool hourly rollups and shipped as a JSON file;
- the five-minute score job stays, it just writes three columns instead of one.

**Rejected:** a learned ranking model served online (latency and ops cost for a 3-person team).
