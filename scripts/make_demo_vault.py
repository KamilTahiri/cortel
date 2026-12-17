"""Generate the fictional demo vault used for Engram's README demo and screenshots.

    python scripts/make_demo_vault.py [output-dir]     (default: demo_vault/)

Four made-up projects (Lumen, Harbor, Tidepool, Quill) with 40 memories written between June and
December 2026: a hub per project, `relates_to` links (a few across projects), `supersedes` chains
that show how decisions evolved, and some archived dead ends. Every name, path and detail is
invented. The output is deterministic (ids are hashes of fixed keys), so re-running only rewrites
the same files. Point Engram at it with  engram --vault demo_vault --db demo.db app
"""
from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engram.models import MEMORY_TYPES, Memory, safe_dirname, slugify  # noqa: E402
from engram.parser import write_file  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# key, project, type, created (YYYY-MM-DD HH), title, summary, body, tags, source_ref, relates_to (keys)
M = []


def mem(key, project, type_, created, title, summary, body, tags=(), refs=(), rel=()):
    M.append(dict(key=key, project=project, type=type_, created=created, title=title, summary=summary,
                  body=body.strip(), tags=list(tags), refs=list(refs), rel=list(rel)))


SUPERSEDES = {}  # new key -> old key
ARCHIVED = {}  # key -> (date, reason)

# ------------------------------------------------------------------------------------------- Lumen
mem("lumen-map", "Lumen", "architecture", "2026-06-03 09", "Lumen service map: gateway, upload workers, feed",
    "Lumen is a photo-sharing API: a Go gateway, queue-driven upload workers and a feed service over Postgres.",
    """
The gateway terminates auth and rate limits, then routes to three services:

- **uploads**: accepts a presigned upload, enqueues a job, workers make thumbnails.
- **feed**: builds per-user timelines from follows and engagement.
- **social**: follows, likes, comments (plain Postgres tables).

Workers talk to the rest only through the queue, so a slow image never blocks an API request.
""", ["architecture", "go", "postgres"], ["services/gateway/main.go", "deploy/compose.yaml"])

mem("lumen-storage", "Lumen", "decision", "2026-06-05 14", "Store photo originals in object storage, not Postgres",
    "Originals go to S3-compatible object storage with presigned uploads; Postgres keeps only metadata and keys.",
    """
**Why:** bytea rows bloated backups (40 GB after the beta) and made replicas lag.

**Rejected:** a filesystem volume per node (no replication), Postgres large objects (same backup problem).

Keys are content hashes, so a re-upload of the same file is free.
""", ["storage", "s3"], ["services/uploads/store.go"], ["lumen-map"])

mem("lumen-compose", "Lumen", "workflow", "2026-06-08 10", "Run the Lumen stack locally with seeded fixtures",
    "`make dev` starts Postgres, MinIO and the queue in compose, migrates, and loads 200 fixture users.",
    """
1. `make dev` (compose up, waits for health checks).
2. `make migrate seed` loads fixtures from `testdata/seed/`.
3. The gateway listens on :8080; MinIO console on :9001 (minio/minio123, local only).

Reset everything with `make nuke`.
""", ["dev-env", "docker"], ["Makefile", "testdata/seed/"], ["lumen-map"])

mem("lumen-feed-v1", "Lumen", "decision", "2026-06-10 11", "Feed ranking v1: reverse-chronological",
    "The first feed is simply newest-first posts from followed accounts, paginated by keyset on (created_at, id).",
    """
**Why:** ship the beta quickly; ranking needs engagement data we do not have yet.

Keyset pagination instead of OFFSET keeps deep scrolls fast.
""", ["feed", "ranking"], ["services/feed/query.go"], ["lumen-map"])

mem("lumen-thumbs", "Lumen", "decision", "2026-06-18 16", "Generate three fixed thumbnail sizes at upload time",
    "Workers render 160, 640 and 1280 px WebP thumbnails on upload instead of resizing on the fly.",
    """
**Why:** on-the-fly resizing needed a CDN with image transforms we cannot self-host cheaply.

**Rejected:** imgproxy in front of storage (another service to run for three sizes).
""", ["images", "workers"], ["services/uploads/thumbs.go"], ["lumen-storage"])

mem("lumen-retry-bug", "Lumen", "bugfix", "2026-06-28 18", "Upload workers processed retried jobs twice",
    "A job outliving the queue's 30 s visibility timeout was redelivered while still running; jobs now extend their lease.",
    """
**Root cause:** large HEIC files took 40+ s; the queue redelivered them to a second worker.

**Fix:** a heartbeat extends the lease every 10 s, and thumbnail writes are idempotent (keyed by content hash).
""", ["queue", "workers"], ["services/uploads/worker.go:88"], ["lumen-thumbs", "lumen-map"])

mem("lumen-feed-v2", "Lumen", "decision", "2026-07-22 10", "Feed ranking v2: engagement score with 48 h decay",
    "Posts are ranked by likes and comments with exponential 48 h decay, recomputed every five minutes.",
    """
**Why:** beta users missed popular posts from the morning by the evening.

Scores live in a `feed_scores` table refreshed by a cron job; the query joins it on post id.
""", ["feed", "ranking"], ["services/feed/score.go"], ["lumen-map", "lumen-feed-v1"])
SUPERSEDES["lumen-feed-v2"] = "lumen-feed-v1"

mem("lumen-heic", "Lumen", "bugfix", "2026-08-02 13", "EXIF orientation ignored on HEIC uploads",
    "HEIC thumbnails came out sideways because the decoder dropped the orientation tag; we now rotate before resizing.",
    """
**Root cause:** the HEIC decoder returns raw pixels without applying EXIF orientation, unlike the JPEG path.

**Fix:** read orientation from the container and rotate explicitly; a fixture per orientation guards it.
""", ["images", "heic"], ["services/uploads/thumbs.go:142"], ["lumen-thumbs"])

mem("lumen-ratelimit", "Lumen", "decision", "2026-09-01 09", "Rate limit at the gateway with per-key token buckets",
    "The gateway keeps a token bucket per API key in Redis (burst 60, 10/s) and returns 429 with Retry-After.",
    """
**Why:** one misbehaving client app saturated the feed service in August.

**Rejected:** limits inside each service (inconsistent), a fixed window counter (bursty at window edges).
""", ["gateway", "redis"], ["services/gateway/limit.go"], ["lumen-map"])

mem("lumen-feed-v3", "Lumen", "decision", "2026-10-14 15", "Feed ranking v3: per-user blend of recency and affinity",
    "Each user's feed blends recency, engagement and follow affinity, with weights learned offline from Tidepool rollups.",
    """
**Why:** v2 favoured already-popular accounts; small creators vanished from feeds.

- affinity = recent likes/comments between the two accounts;
- weights are fitted weekly on the Tidepool hourly rollups and shipped as a JSON file;
- the five-minute score job stays, it just writes three columns instead of one.

**Rejected:** a learned ranking model served online (latency and ops cost for a 3-person team).
""", ["feed", "ranking", "personalization"], ["services/feed/blend.go", "services/feed/weights.json"],
    ["lumen-map", "lumen-feed-v2", "lumen-ratelimit", "lumen-retry-bug", "tide-rollups", "tide-ingest", "lumen-thumbs",
     "lumen-storage", "lumen-heic", "lumen-compose"])
SUPERSEDES["lumen-feed-v3"] = "lumen-feed-v2"

# ------------------------------------------------------------------------------------------ Harbor
mem("harbor-arch", "Harbor", "architecture", "2026-06-15 10", "Harbor pipeline: plan, diff, apply",
    "Harbor is a small deploy CLI in Rust: it plans the desired state, diffs it against hosts, then applies over SSH.",
    """
- **plan** reads `harbor.toml` and resolves artifacts and secrets references.
- **diff** asks each host for its current state (a JSON manifest) and prints the changes.
- **apply** runs steps per host with bounded parallelism and stops at the first failed health check.

Lumen is its first real user.
""", ["architecture", "rust", "deploy"], ["src/main.rs", "src/plan.rs"], ["lumen-map"])

mem("harbor-toml", "Harbor", "decision", "2026-06-16 12", "Harbor config in TOML, not YAML",
    "harbor.toml is TOML: no implicit typing surprises, and serde gives precise error locations.",
    """
**Why:** YAML turned `version: 1.10` into 1.1 for a beta user.

**Rejected:** HCL (another parser and a smaller ecosystem in Rust).
""", ["config"], ["src/config.rs"], ["harbor-arch"])

mem("harbor-rollback-v1", "Harbor", "decision", "2026-06-20 17", "Rollback by redeploying the previous artifact",
    "`harbor rollback` re-runs apply with the previous artifact version recorded in the host manifest.",
    """
Simple and uses the same code path as a normal deploy. Downside: a rollback takes as long as a deploy.
""", ["rollback"], ["src/rollback.rs"], ["harbor-arch"])

mem("harbor-release", "Harbor", "workflow", "2026-07-01 09", "Harbor release: tag, static builds, checksums",
    "Releases are cut from a tag: CI builds static musl and Windows binaries and publishes SHA-256 checksums.",
    """
1. Bump `Cargo.toml`, update the changelog, tag `vX.Y.Z`.
2. CI builds `x86_64-unknown-linux-musl`, `aarch64-unknown-linux-musl` and `x86_64-pc-windows-msvc`.
3. The release job uploads binaries plus `SHA256SUMS`; the installer script verifies it.
""", ["release", "ci"], [".github/workflows/release.yml"], ["harbor-arch"])

mem("harbor-ssh-hang", "Harbor", "bugfix", "2026-07-09 15", "Apply hung waiting for an SSH passphrase prompt",
    "With agent forwarding off, ssh prompted for a key passphrase on a hidden TTY and apply waited forever.",
    """
**Root cause:** we spawned `ssh` without `BatchMode=yes`, so it could prompt.

**Fix:** always pass `-o BatchMode=yes -o ConnectTimeout=10`; a missing key now fails fast with a clear error.
""", ["ssh"], ["src/transport/ssh.rs:57"], ["harbor-arch"])

mem("harbor-secrets", "Harbor", "decision", "2026-07-15 11", "Resolve secrets at apply time from the OS keychain",
    "Plans hold only secret references; apply resolves them from the OS keychain so plan files are safe to share.",
    """
**Why:** a plan file pasted into a bug report leaked a database URL.

**Rejected:** encrypted values inside harbor.toml (key distribution problem), env vars (end up in shell history).
""", ["secrets", "security"], ["src/secrets.rs"], ["harbor-arch", "harbor-toml"])

mem("harbor-nomad", "Harbor", "note", "2026-07-28 16", "Spike: Nomad as Harbor's execution backend",
    "Tried driving deploys through Nomad jobs instead of SSH; it worked but required agents on every host.",
    """
Nomad gave scheduling and health checks for free, but every target would need a Nomad client and a server
cluster: too heavy for the small fleets Harbor is for.
""", ["spike"], [], ["harbor-arch"])
ARCHIVED["harbor-nomad"] = ("2026-08-04", "Dropped: SSH-only stays the design goal; agents on every host are out of scope.")

mem("harbor-diff-order", "Harbor", "bugfix", "2026-08-12 10", "Diff showed spurious changes from map ordering",
    "Host manifests serialized HashMaps in random order, so diff reported changes on every run; we now use BTreeMap.",
    """
**Root cause:** `HashMap` iteration order differs per process, and diff compared serialized JSON text.

**Fix:** `BTreeMap` for every manifest map, and diff compares parsed values, not text.
""", ["diff"], ["src/manifest.rs", "src/diff.rs:31"], ["harbor-arch"])

mem("harbor-rollback-v2", "Harbor", "decision", "2026-08-30 14", "Rollback via blue/green switch with health-gated cutover",
    "Hosts keep the previous release beside the new one; rollback flips a symlink and reloads, in seconds.",
    """
**Why:** a 6-minute rollback during a Lumen incident was too slow.

Apply now installs into `releases/<version>`, checks health on a side port, then flips `current`.
""", ["rollback", "blue-green"], ["src/rollback.rs", "src/apply.rs"], ["harbor-arch", "harbor-rollback-v1", "lumen-map"])
SUPERSEDES["harbor-rollback-v2"] = "harbor-rollback-v1"

mem("harbor-plugins", "Harbor", "decision", "2026-09-20 13", "Harbor plugins as WASM components",
    "Custom steps are WASM components run in wasmtime with explicit capabilities, not native dynamic libraries.",
    """
**Why:** native plugins crashed the CLI and had full access to the machine.

**Rejected:** dylibs (ABI breaks across Rust versions), subprocess plugins (slow startup on Windows).
""", ["plugins", "wasm"], ["src/plugins/"], ["harbor-arch", "harbor-secrets"])

# ---------------------------------------------------------------------------------------- Tidepool
mem("tide-ingest", "Tidepool", "architecture", "2026-08-05 09", "Tidepool ingestion: Kafka, stream enrichment, ClickHouse",
    "Tidepool collects product events: clients post to an edge collector, Kafka buffers, an enricher writes to ClickHouse.",
    """
- **collector**: validates and batches events, writes to Kafka topic `events.raw`.
- **enricher**: adds geo and device info, drops bots, writes `events.clean`.
- **sink**: ClickHouse Kafka engine table into a MergeTree partitioned by day.

Lumen is the first producer.
""", ["architecture", "kafka", "clickhouse"], ["collector/", "enricher/", "sql/schema.sql"], ["lumen-map"])

mem("tide-avro", "Tidepool", "decision", "2026-08-06 11", "Event schema: Avro with a schema registry",
    "Events are Avro records validated against a schema registry at the collector.",
    """
**Why:** schema evolution rules and compact encoding out of the box.
""", ["schema", "avro"], ["schemas/"], ["tide-ingest"])

mem("tide-druid", "Tidepool", "note", "2026-08-08 15", "Spike: Druid as the analytics store",
    "Evaluated Druid against ClickHouse on a week of Lumen events; Druid needed five process types to run.",
    """
Query speed was comparable on rollups; ClickHouse was much simpler to operate and won on ad-hoc SQL.
""", ["spike"], [], ["tide-ingest"])
ARCHIVED["tide-druid"] = ("2026-08-20", "ClickHouse chosen; Druid's operational footprint does not fit the team.")

mem("tide-idempotent", "Tidepool", "decision", "2026-08-14 10", "Idempotent upserts keyed by event_id instead of exactly-once",
    "We accept at-least-once delivery and deduplicate on event_id with ReplacingMergeTree, rather than Kafka transactions.",
    """
**Why:** exactly-once across Kafka and ClickHouse needs transactional sinks we do not have.

Queries that must be exact use `FINAL` or the deduplicated rollups.
""", ["kafka", "clickhouse", "dedup"], ["sql/schema.sql:12"], ["tide-ingest"])

mem("tide-late-events", "Tidepool", "bugfix", "2026-08-25 17", "Late events landed in the wrong daily partition",
    "Partitioning used the collector's local date; events after midnight UTC+2 went to the previous day.",
    """
**Root cause:** `toDate(received_at)` ran in the server time zone, not UTC.

**Fix:** partition on `toDate(event_time, 'UTC')`, and backfill the two affected weeks.
""", ["timezones", "clickhouse"], ["sql/schema.sql:20"], ["tide-ingest", "tide-backfill"])

mem("tide-rollups", "Tidepool", "decision", "2026-09-03 12", "Hourly rollups materialized; raw events kept 30 days",
    "Materialized views build hourly rollups per event type and dimension; raw events expire after 30 days via TTL.",
    """
**Why:** raw storage grew 9 GB a day and most questions are hourly or coarser.

Lumen's feed weights are fitted on these rollups.
""", ["clickhouse", "retention"], ["sql/rollups.sql"], ["tide-ingest", "tide-idempotent"])

mem("tide-backfill", "Tidepool", "workflow", "2026-09-10 10", "Backfill a day of events safely",
    "Backfills replay from object-storage archives into a staging table, compare counts, then swap partitions atomically.",
    """
1. `tidepool backfill --day 2026-08-24 --into staging`.
2. Compare counts per event type against the archive manifest.
3. `ALTER TABLE events REPLACE PARTITION ... FROM staging` (atomic).
""", ["backfill", "ops"], ["cli/backfill.py"], ["tide-ingest"])

mem("tide-hot-key", "Tidepool", "bugfix", "2026-09-28 14", "Consumer lag spiked on a hot partition key",
    "Keying Kafka messages by account id sent one huge tenant to a single partition; we now key by session id.",
    """
**Root cause:** one enterprise account produced 30% of traffic, all on partition 7.

**Fix:** key by session id (ordering per session is all we need) and alert on per-partition lag.
""", ["kafka", "performance"], ["collector/producer.go:44"], ["tide-ingest"])

mem("tide-protobuf", "Tidepool", "decision", "2026-10-02 16", "Event schema: Protobuf with buf breaking-change checks",
    "Schemas moved to Protobuf; `buf breaking` in CI rejects incompatible changes, and the registry is gone.",
    """
**Why:** the registry was one more service to run, and client teams already used Protobuf.

**Rejected:** keeping Avro with schemas vendored into clients (drift between copies).
""", ["schema", "protobuf"], ["proto/events.proto", "buf.yaml"], ["tide-ingest", "tide-avro"])
SUPERSEDES["tide-protobuf"] = "tide-avro"

mem("tide-dashboards", "Tidepool", "decision", "2026-10-20 11", "Dashboards query rollups only; raw access is sampled",
    "Dashboards read only rollup tables; analysts reach raw events through a 10% sampled view.",
    """
**Why:** one dashboard scanning raw events slowed every other query at 9 am, including Lumen's weekly
feed-weight fit.
""", ["dashboards", "clickhouse"], ["sql/views.sql"], ["tide-rollups", "lumen-feed-v3"])

# -------------------------------------------------------------------------------------------- Quill
mem("quill-pipeline", "Quill", "architecture", "2026-10-01 10", "Quill build pipeline: parse, link, render, index",
    "Quill turns a docs folder into a static site: parse Markdown, build the link graph, render pages, build search.",
    """
Each stage is a pure function over the previous stage's output, cached by content hash:

1. **parse**: Markdown to an AST (unified/remark).
2. **link**: resolve relative links and anchors, report broken ones.
3. **render**: HTML with the theme.
4. **index**: the client-side search index.
""", ["architecture", "typescript", "docs"], ["src/build/index.ts"], ["harbor-release"])

mem("quill-remark", "Quill", "decision", "2026-10-03 14", "One unified/remark pipeline for all Markdown",
    "All Markdown goes through a single unified pipeline with our plugins, instead of mixing parsers per feature.",
    """
**Why:** two parsers disagreed about lists inside admonitions.
""", ["markdown"], ["src/build/parse.ts"], ["quill-pipeline"])

mem("quill-search-v1", "Quill", "decision", "2026-10-08 12", "Client search: one prebuilt index as static JSON",
    "The build writes one FTS-style JSON index that the browser downloads on first search.",
    """
Fine for small sites; the index is about 8% of the site's text size.
""", ["search"], ["src/build/search.ts"], ["quill-pipeline"])

mem("quill-preview", "Quill", "workflow", "2026-10-12 09", "Preview docs locally with live reload",
    "`quill dev` serves the site, watches the docs folder and rebuilds only changed pages, reloading the browser.",
    """
Uses the same content-hash cache as production builds, so a one-page edit rebuilds in under 100 ms.
""", ["dev-env"], ["src/cli/dev.ts"], ["quill-pipeline"])

mem("quill-links", "Quill", "bugfix", "2026-10-22 16", "Relative links broke when pages moved between folders",
    "Links were resolved against the output path instead of the source file, so moved pages linked to 404s.",
    """
**Root cause:** the link stage ran after render, when only output paths were known.

**Fix:** resolve against the source file in the link stage, and fail the build on unresolved links.
""", ["links"], ["src/build/link.ts:73"], ["quill-pipeline"])

mem("quill-incremental", "Quill", "decision", "2026-11-02 11", "Incremental builds keyed by content hash",
    "Every stage caches its output under a hash of its inputs, so unchanged pages are never re-rendered.",
    """
**Why:** a 2,000-page site took 90 s to build; now about 4 s after one edit.
""", ["performance", "cache"], ["src/build/cache.ts"], ["quill-pipeline", "quill-preview"])

mem("quill-mdx", "Quill", "note", "2026-11-05 15", "Spike: MDX support",
    "Prototyped MDX pages; it pulled a React runtime into every page and slowed builds threefold.",
    """
Interactive components can be embedded with plain custom elements instead.
""", ["spike", "mdx"], [], ["quill-pipeline", "quill-remark"])
ARCHIVED["quill-mdx"] = ("2026-11-12", "Not pursued: custom elements cover interactive examples without a React runtime.")

mem("quill-search-v2", "Quill", "decision", "2026-11-18 13", "Client search: lazy sharded index on WASM SQLite",
    "Search loads a SQLite FTS5 database in WASM and fetches only the pages of it a query touches over HTTP ranges.",
    """
**Why:** large sites shipped a 6 MB JSON index before the first result appeared.

**Rejected:** a hosted search service (Quill sites must stay fully static).
""", ["search", "sqlite", "wasm"], ["src/build/search.ts", "src/client/search.ts"],
    ["quill-pipeline", "quill-search-v1", "quill-incremental"])
SUPERSEDES["quill-search-v2"] = "quill-search-v1"

mem("quill-contrast", "Quill", "bugfix", "2026-11-25 10", "Dark-mode code blocks lost contrast",
    "Syntax colours were tuned for light mode only; comments fell to 2.1:1 on the dark background.",
    """
**Fix:** a separate dark token palette checked in CI against WCAG AA (4.5:1) for every token colour.
""", ["theme", "accessibility"], ["src/theme/code.css"], ["quill-pipeline"])

mem("quill-versions", "Quill", "decision", "2026-12-04 14", "Versioned docs from git worktrees per release branch",
    "Each release branch is checked out as a git worktree and built into /vX.Y/, sharing one cache.",
    """
**Why:** copying docs folders per version drifted; branches are already the source of truth.
""", ["versions", "git"], ["src/build/versions.ts"], ["quill-pipeline", "quill-incremental", "harbor-release"])


def mid(key: str, type_: str) -> str:
    return f"{MEMORY_TYPES[type_]}_{hashlib.sha1(key.encode()).hexdigest()[:6]}"


def ts(created: str) -> str:
    day, hour = created.split()
    return f"{day}T{int(hour):02d}:00:00Z"


def build(out: Path) -> int:
    ids = {m["key"]: mid(m["key"], m["type"]) for m in M}
    assert len(set(ids.values())) == len(ids), "id collision"
    by_key = {m["key"]: m for m in M}
    superseded_by = {old: new for new, old in SUPERSEDES.items()}
    if out.exists():
        shutil.rmtree(out)
    for m in M:
        status, updated, body = "active", ts(m["created"]), m["body"]
        if m["key"] in superseded_by:
            status, updated = "superseded", ts(by_key[superseded_by[m["key"]]]["created"])
        if m["key"] in ARCHIVED:
            day, reason = ARCHIVED[m["key"]]
            status, updated = "archived", f"{day}T12:00:00Z"
            body += f"\n\n**Archived {day}:** {reason}"
        new = SUPERSEDES.get(m["key"])
        mem_ = Memory(
            id=ids[m["key"]], title=m["title"], type=m["type"], project=m["project"], status=status,
            created=ts(m["created"]), updated=updated,
            supersedes=ids[new] if new else None,
            superseded_by=ids[superseded_by[m["key"]]] if m["key"] in superseded_by else None,
            relates_to=[ids[k] for k in m["rel"] if k != new], tags=m["tags"], source_ref=m["refs"],
            summary=m["summary"], body=body + "\n")
        mem_.validate()
        write_file(out / safe_dirname(m["project"]) / f"{mem_.id}_{slugify(m['title'])}.md", mem_)
    return len(M)


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "demo_vault"
    print(f"wrote {build(target)} memories to {target}")
