---
id: dec_ece908
title: Hourly rollups materialized; raw events kept 30 days
type: decision
project: Tidepool
status: active
created: '2026-09-03T12:00:00Z'
updated: '2026-09-03T12:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
- dec_c702c7
tags:
- clickhouse
- retention
source_ref:
- sql/rollups.sql
summary: Materialized views build hourly rollups per event type and dimension; raw events expire after 30 days via TTL.
---

**Why:** raw storage grew 9 GB a day and most questions are hourly or coarser.

Lumen's feed weights are fitted on these rollups.
