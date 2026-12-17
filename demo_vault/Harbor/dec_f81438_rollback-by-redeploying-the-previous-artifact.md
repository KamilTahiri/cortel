---
id: dec_f81438
title: Rollback by redeploying the previous artifact
type: decision
project: Harbor
status: superseded
created: '2026-06-20T17:00:00Z'
updated: '2026-08-30T14:00:00Z'
supersedes: null
superseded_by: dec_a0a223
relates_to:
- arch_ec0f13
tags:
- rollback
source_ref:
- src/rollback.rs
summary: '`harbor rollback` re-runs apply with the previous artifact version recorded in the host manifest.'
---

Simple and uses the same code path as a normal deploy. Downside: a rollback takes as long as a deploy.
