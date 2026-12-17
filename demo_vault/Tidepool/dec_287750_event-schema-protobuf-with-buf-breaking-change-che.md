---
id: dec_287750
title: 'Event schema: Protobuf with buf breaking-change checks'
type: decision
project: Tidepool
status: active
created: '2026-10-02T16:00:00Z'
updated: '2026-10-02T16:00:00Z'
supersedes: dec_493163
superseded_by: null
relates_to:
- arch_211c42
tags:
- schema
- protobuf
source_ref:
- proto/events.proto
- buf.yaml
summary: Schemas moved to Protobuf; `buf breaking` in CI rejects incompatible changes, and the registry is gone.
---

**Why:** the registry was one more service to run, and client teams already used Protobuf.

**Rejected:** keeping Avro with schemas vendored into clients (drift between copies).
