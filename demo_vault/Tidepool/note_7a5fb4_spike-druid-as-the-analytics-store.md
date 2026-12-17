---
id: note_7a5fb4
title: 'Spike: Druid as the analytics store'
type: note
project: Tidepool
status: archived
created: '2026-08-08T15:00:00Z'
updated: '2026-08-20T12:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_211c42
tags:
- spike
source_ref: []
summary: Evaluated Druid against ClickHouse on a week of Lumen events; Druid needed five process types to run.
---

Query speed was comparable on rollups; ClickHouse was much simpler to operate and won on ad-hoc SQL.

**Archived 2026-08-20:** ClickHouse chosen; Druid's operational footprint does not fit the team.
