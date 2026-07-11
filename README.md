# Faceless Channel Tracker — reliable setup (v2, raw-dump architecture)

Finds new high-performing faceless YouTube channels on NexLev on a schedule and adds
the genuinely new ones to your Notion tracker. No duplicates, no silent data loss.

## Why v2 exists

v1 had the AI normalize NexLev's data before writing candidates.json. On 2026-07-03
that silently destroyed an entire bucket: NexLev's `find_outlier_faceless_channels`
returns a different schema than `search_niche_finder_channels` (flat `avgMonthlyViews`
instead of `stats.monthlyViews`, `isMonetized` instead of `isMonetizationEnabled`, the
YouTube id hidden inside `url`, no creation date at all), and the AI read the wrong
field names — every outlier channel scored 0 views and got dropped before any safety
check could see it. 12 qualifying channels, including one at outlier score 32.87,
never reached Notion.

v2 removes the AI from data handling completely:

```
AI agent   : calls NexLev tools, saves RAW responses verbatim to raw/*.json
             (an MCP result may be an envelope of content blocks — save the whole
             thing; the normalizer unwraps it)
Script 1   : normalize_candidates.py — unwraps the MCP envelope, knows BOTH schemas,
             maps to one shape, applies all filters, dedupes, writes candidates.json,
             prints loud per-reason drop counts and WARNINGs for suspicious patterns,
             and EXITS NONZERO if rows collapse to a structural missing-id failure
Script 2   : notion_writer.py — reads every existing Channel ID from Notion,
             writes only genuinely new channels, prints real page ids
```

## Files

| File | Role |
|---|---|
| `routine_prompt.md` | Instructions for the Claude routine (paste into the routine) |
| `normalize_candidates.py` | Schema mapping + filtering + dedup (deterministic) |
| `notion_writer.py` | Exact Notion dedup + page writes (deterministic) |
| `audit_channel_ids.py` | One-time manual audit of existing Notion Channel IDs |
| `requirements.txt` | Python deps (just `requests`) |

## Selection criteria (enforced by normalize_candidates.py)

**Vidrush Scan** — `search_niche_finder_channels`, query `"*"`, pages 1-2:
faceless, monetized, not shorts-only, created ≤ 90 days, ≥ 500K monthly views,
avg video length 600–2700s (10–45 min).

**Outlier Pass** — `find_outlier_faceless_channels`, outlierScore ≥ 1.5:
created ≤ 90 days, monetized, ≥ 500K monthly views, length 600–2700s,
sleep-tagged channels excluded (they belong to the Sleep bucket).

**Sleep Scan** — 5 semantic queries ("sleep stories", "sleep meditation", "bedtime
history documentary narration", "calm long-form sleep narration", "relaxing sleep
documentary"), pages 1-2, minScore 0.35, plus a sleep-tagged outlier pass:
faceless, monetized, created ≤ 90 days, length 600–2400s (10–40 min),
**≥ 500K monthly views (the global floor applies here too** — the API query uses
200K to cast a wider net, but the floor decides). Kept: top 5 by outlier score,
except outlierScore ≥ 3 AND age ≤ 45 days always stays.

**All buckets**: deduped by `ytChannelId` (highest outlier score wins), and every id
must match `UC` + 22 chars — NexLev DB row ids are rejected loudly.

## Duplicate prevention

The dedup key is the **Channel ID** property (the YouTube `UC...` id — stable for a
channel's lifetime, unlike titles or handles). `notion_writer.py` reads *every*
existing Channel ID from the database on each run (paginated, exact string match)
and skips candidates already present. Notion has no unique-constraint feature, so
this exact in-memory comparison is the strongest guarantee available. A channel
added on Monday will be skipped on Wednesday, next week, and forever.

Extra guard: if Notion returns **zero** existing channels, the writer refuses to run
(that pattern means the integration lost access to the database — writing would
re-add everything). Override with `ALLOW_EMPTY_DB=1` only for a genuinely empty DB.

## One-time setup

### 1. Notion integration token (2 minutes)
- https://www.notion.so/my-integrations → **New integration** → name it
  "Faceless Tracker" → copy the **Internal Integration Secret** (starts with `ntn_`).
- Open the "📊 Faceless Channel Tracker" database → **•••** → **Connections** →
  add the integration. (Skip this and the script sees an empty DB — and refuses to run.)

### 2. Repo
Put these files in a GitHub repo attached to the routine.

### 3. Routine configuration
- Attach the repo to your Claude routine.
- Environment secret: `NOTION_TOKEN = ntn_...`
- Routine instructions: contents of `routine_prompt.md`.
- Schedule: every other day (set the cron in the routine schedule; the scripts are
  idempotent, so an extra run never creates duplicates — worst case it writes 0).

### 4. Network allowlist
If a run errors with `403 host_not_allowed`, add `api.notion.com` to the routine
environment's **Allowed domains**.

### 5. First run only
Run `NOTION_TOKEN=ntn_... python audit_channel_ids.py` once by hand to flag any messy
Channel IDs already in the DB (URLs stored as ids, whitespace, duplicates). Fix
flagged rows manually so the writer's exact matching works from day one.

## candidates.json shape (produced by normalize_candidates.py)

```json
[
  {
    "ytChannelId": "UCxxxxxxxxxxxxxxxxxxxxxx",
    "title": "Channel Name",
    "channelCreationDate": "2026-05-01",
    "outlierScore": 3.4,
    "discoverySource": "Vidrush Scan",
    "category": { "name": "History" },
    "tags": ["history"],
    "stats": {
      "subscribers": 12000,
      "monthlyViews": 800000,
      "monthlyRevenue": 2100.50,
      "avgVideoLength": 900,
      "rpm": { "total": 4.2 }
    },
    "lastUploadedVideos": [
      { "videoId": "abc123", "viewCount": 50000 }
    ]
  }
]
```

Missing fields are fine — the writer only sets what's present, and always leaves
`Doability` blank for your manual review.

## Env vars (all optional except the token)

| Var | Default | Meaning |
|---|---|---|
| `NOTION_TOKEN` | — (required) | Notion internal integration secret |
| `NOTION_DATABASE_ID` | the tracker DB | Target database |
| `CANDIDATES_FILE` | `candidates.json` | Writer input path |
| `MIN_MONTHLY_VIEWS` | `500000` | Global view floor (writer backstop) |
| `ALLOW_EMPTY_DB` | unset | Let the writer run against an empty database |
