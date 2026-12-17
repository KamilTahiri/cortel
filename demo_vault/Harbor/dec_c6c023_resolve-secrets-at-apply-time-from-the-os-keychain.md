---
id: dec_c6c023
title: Resolve secrets at apply time from the OS keychain
type: decision
project: Harbor
status: active
created: '2026-07-15T11:00:00Z'
updated: '2026-07-15T11:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
- dec_ac1b36
tags:
- secrets
- security
source_ref:
- src/secrets.rs
summary: Plans hold only secret references; apply resolves them from the OS keychain so plan files are safe to share.
---

**Why:** a plan file pasted into a bug report leaked a database URL.

**Rejected:** encrypted values inside harbor.toml (key distribution problem), env vars (end up in shell history).
