---
id: dec_9bcb74
title: Harbor plugins as WASM components
type: decision
project: Harbor
status: active
created: '2026-09-20T13:00:00Z'
updated: '2026-09-20T13:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
- dec_c6c023
tags:
- plugins
- wasm
source_ref:
- src/plugins/
summary: Custom steps are WASM components run in wasmtime with explicit capabilities, not native dynamic libraries.
---

**Why:** native plugins crashed the CLI and had full access to the machine.

**Rejected:** dylibs (ABI breaks across Rust versions), subprocess plugins (slow startup on Windows).
