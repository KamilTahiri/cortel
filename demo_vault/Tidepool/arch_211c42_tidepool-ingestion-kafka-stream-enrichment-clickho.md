---
id: arch_211c42
title: 'Tidepool ingestion: Kafka, stream enrichment, ClickHouse'
type: architecture
project: Tidepool
status: active
created: '2026-08-05T09:00:00Z'
updated: '2026-08-05T09:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_0d1044
tags:
- architecture
- kafka
- clickhouse
source_ref:
- collector/
- enricher/
- sql/schema.sql
summary: 'Tidepool collects product events: clients post to an edge collector, Kafka buffers, an enricher writes to ClickHouse.'
---

- **collector**: validates and batches events, writes to Kafka topic `events.raw`.
- **enricher**: adds geo and device info, drops bots, writes `events.clean`.
- **sink**: ClickHouse Kafka engine table into a MergeTree partitioned by day.

Lumen is the first producer.
