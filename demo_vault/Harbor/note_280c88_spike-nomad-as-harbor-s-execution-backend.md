---
id: note_280c88
title: 'Spike: Nomad as Harbor''s execution backend'
type: note
project: Harbor
status: archived
created: '2026-07-28T16:00:00Z'
updated: '2026-08-04T12:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
tags:
- spike
source_ref: []
summary: Tried driving deploys through Nomad jobs instead of SSH; it worked but required agents on every host.
---

Nomad gave scheduling and health checks for free, but every target would need a Nomad client and a server
cluster: too heavy for the small fleets Harbor is for.

**Archived 2026-08-04:** Dropped: SSH-only stays the design goal; agents on every host are out of scope.
