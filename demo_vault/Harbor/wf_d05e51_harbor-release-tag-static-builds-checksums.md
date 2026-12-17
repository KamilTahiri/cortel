---
id: wf_d05e51
title: 'Harbor release: tag, static builds, checksums'
type: workflow
project: Harbor
status: active
created: '2026-07-01T09:00:00Z'
updated: '2026-07-01T09:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
tags:
- release
- ci
source_ref:
- .github/workflows/release.yml
summary: 'Releases are cut from a tag: CI builds static musl and Windows binaries and publishes SHA-256 checksums.'
---

1. Bump `Cargo.toml`, update the changelog, tag `vX.Y.Z`.
2. CI builds `x86_64-unknown-linux-musl`, `aarch64-unknown-linux-musl` and `x86_64-pc-windows-msvc`.
3. The release job uploads binaries plus `SHA256SUMS`; the installer script verifies it.
