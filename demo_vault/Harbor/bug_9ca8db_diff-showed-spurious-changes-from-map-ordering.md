---
id: bug_9ca8db
title: Diff showed spurious changes from map ordering
type: bugfix
project: Harbor
status: active
created: '2026-08-12T10:00:00Z'
updated: '2026-08-12T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
tags:
- diff
source_ref:
- src/manifest.rs
- src/diff.rs:31
summary: Host manifests serialized HashMaps in random order, so diff reported changes on every run; we now use BTreeMap.
---

**Root cause:** `HashMap` iteration order differs per process, and diff compared serialized JSON text.

**Fix:** `BTreeMap` for every manifest map, and diff compares parsed values, not text.
