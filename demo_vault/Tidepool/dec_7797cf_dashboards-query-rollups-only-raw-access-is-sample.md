---
id: dec_7797cf
title: Dashboards query rollups only; raw access is sampled
type: decision
project: Tidepool
status: active
created: '2026-10-20T11:00:00Z'
updated: '2026-10-20T11:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- dec_ece908
- dec_427e35
tags:
- dashboards
- clickhouse
source_ref:
- sql/views.sql
summary: Dashboards read only rollup tables; analysts reach raw events through a 10% sampled view.
---

**Why:** one dashboard scanning raw events slowed every other query at 9 am, including Lumen's weekly
feed-weight fit.
