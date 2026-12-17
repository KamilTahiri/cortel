---
id: bug_cbe2fe
title: Late events landed in the wrong daily partition
type: bugfix
project: Tidepool
status: active
created: '2026-08-25T17:00:00Z'
updated: '2026-08-25T17:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
- wf_abad96
tags:
- timezones
- clickhouse
source_ref:
- sql/schema.sql:20
summary: Partitioning used the collector's local date; events after midnight UTC+2 went to the previous day.
---

**Root cause:** `toDate(received_at)` ran in the server time zone, not UTC.

**Fix:** partition on `toDate(event_time, 'UTC')`, and backfill the two affected weeks.
