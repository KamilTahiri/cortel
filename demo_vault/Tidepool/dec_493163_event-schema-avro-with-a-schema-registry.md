---
id: dec_493163
title: 'Event schema: Avro with a schema registry'
type: decision
project: Tidepool
status: superseded
created: '2026-08-06T11:00:00Z'
updated: '2026-10-02T16:00:00Z'
supersedes: null
superseded_by: dec_287750
relates_to:
- arch_211c42
tags:
- schema
- avro
source_ref:
- schemas/
summary: Events are Avro records validated against a schema registry at the collector.
---

**Why:** schema evolution rules and compact encoding out of the box.
