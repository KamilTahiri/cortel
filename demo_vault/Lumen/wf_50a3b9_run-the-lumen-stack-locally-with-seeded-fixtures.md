---
id: wf_50a3b9
title: Run the Lumen stack locally with seeded fixtures
type: workflow
project: Lumen
status: active
created: '2026-06-08T10:00:00Z'
updated: '2026-06-08T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_0d1044
tags:
- dev-env
- docker
source_ref:
- Makefile
- testdata/seed/
summary: '`make dev` starts Postgres, MinIO and the queue in compose, migrates, and loads 200 fixture users.'
---

1. `make dev` (compose up, waits for health checks).
2. `make migrate seed` loads fixtures from `testdata/seed/`.
3. The gateway listens on :8080; MinIO console on :9001 (minio/minio123, local only).

Reset everything with `make nuke`.
