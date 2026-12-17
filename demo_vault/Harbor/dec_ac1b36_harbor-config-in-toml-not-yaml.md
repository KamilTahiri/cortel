---
id: dec_ac1b36
title: Harbor config in TOML, not YAML
type: decision
project: Harbor
status: active
created: '2026-06-16T12:00:00Z'
updated: '2026-06-16T12:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
tags:
- config
source_ref:
- src/config.rs
summary: 'harbor.toml is TOML: no implicit typing surprises, and serde gives precise error locations.'
---

**Why:** YAML turned `version: 1.10` into 1.1 for a beta user.

**Rejected:** HCL (another parser and a smaller ecosystem in Rust).
