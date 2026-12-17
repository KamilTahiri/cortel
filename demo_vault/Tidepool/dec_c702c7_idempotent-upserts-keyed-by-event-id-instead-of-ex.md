---
id: dec_c702c7
title: Idempotent upserts keyed by event_id instead of exactly-once
type: decision
project: Tidepool
status: active
created: '2026-08-14T10:00:00Z'
updated: '2026-08-14T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
tags:
- kafka
- clickhouse
- dedup
source_ref:
- sql/schema.sql:12
summary: We accept at-least-once delivery and deduplicate on event_id with ReplacingMergeTree, rather than Kafka transactions.
---

**Why:** exactly-once across Kafka and ClickHouse needs transactional sinks we do not have.

Queries that must be exact use `FINAL` or the deduplicated rollups.
