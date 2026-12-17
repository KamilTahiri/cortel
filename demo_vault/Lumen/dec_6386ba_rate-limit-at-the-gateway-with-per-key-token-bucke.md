---
id: dec_6386ba
title: Rate limit at the gateway with per-key token buckets
type: decision
project: Lumen
status: active
created: '2026-09-01T09:00:00Z'
updated: '2026-09-01T09:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_0d1044
tags:
- gateway
- redis
source_ref:
- services/gateway/limit.go
summary: The gateway keeps a token bucket per API key in Redis (burst 60, 10/s) and returns 429 with Retry-After.
---

**Why:** one misbehaving client app saturated the feed service in August.

**Rejected:** limits inside each service (inconsistent), a fixed window counter (bursty at window edges).
