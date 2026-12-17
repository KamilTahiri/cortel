---
id: arch_0d1044
title: 'Lumen service map: gateway, upload workers, feed'
type: architecture
project: Lumen
status: active
created: '2026-06-03T09:00:00Z'
updated: '2026-06-03T09:00:00Z'
supersedes: null
superseded_by: null
relates_to: []
tags:
- architecture
- go
- postgres
source_ref:
- services/gateway/main.go
- deploy/compose.yaml
summary: 'Lumen is a photo-sharing API: a Go gateway, queue-driven upload workers and a feed service over Postgres.'
---

The gateway terminates auth and rate limits, then routes to three services:

- **uploads**: accepts a presigned upload, enqueues a job, workers make thumbnails.
- **feed**: builds per-user timelines from follows and engagement.
- **social**: follows, likes, comments (plain Postgres tables).

Workers talk to the rest only through the queue, so a slow image never blocks an API request.
