---
id: arch_ec0f13
title: 'Harbor pipeline: plan, diff, apply'
type: architecture
project: Harbor
status: active
created: '2026-06-15T10:00:00Z'
updated: '2026-06-15T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_0d1044
tags:
- architecture
- rust
- deploy
source_ref:
- src/main.rs
- src/plan.rs
summary: 'Harbor is a small deploy CLI in Rust: it plans the desired state, diffs it against hosts, then applies over SSH.'
---

- **plan** reads `harbor.toml` and resolves artifacts and secrets references.
- **diff** asks each host for its current state (a JSON manifest) and prints the changes.
- **apply** runs steps per host with bounded parallelism and stops at the first failed health check.

Lumen is its first real user.
