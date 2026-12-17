---
id: wf_abad96
title: Backfill a day of events safely
type: workflow
project: Tidepool
status: active
created: '2026-09-10T10:00:00Z'
updated: '2026-09-10T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
tags:
- backfill
- ops
source_ref:
- cli/backfill.py
summary: Backfills replay from object-storage archives into a staging table, compare counts, then swap partitions atomically.
---

1. `tidepool backfill --day 2026-08-24 --into staging`.
2. Compare counts per event type against the archive manifest.
3. `ALTER TABLE events REPLACE PARTITION ... FROM staging` (atomic).
