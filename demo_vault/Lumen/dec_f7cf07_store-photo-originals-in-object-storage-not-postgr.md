---
id: dec_f7cf07
title: Store photo originals in object storage, not Postgres
type: decision
project: Lumen
status: active
created: '2026-06-05T14:00:00Z'
updated: '2026-06-05T14:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_0d1044
tags:
- storage
- s3
source_ref:
- services/uploads/store.go
summary: Originals go to S3-compatible object storage with presigned uploads; Postgres keeps only metadata and keys.
---

**Why:** bytea rows bloated backups (40 GB after the beta) and made replicas lag.

**Rejected:** a filesystem volume per node (no replication), Postgres large objects (same backup problem).

Keys are content hashes, so a re-upload of the same file is free.
