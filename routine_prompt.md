# Faceless Channel Tracker — Routine (raw-dump architecture)

**Goal:** Every scheduled run, find high-performing faceless YouTube channels on NexLev
and get the genuinely new ones into the Notion tracker. Two scripts do all the data
work; you (the agent) only call tools and save their output.

## THE ONE RULE THAT MATTERS

**You never reshape, normalize, filter, or dedupe channel data. Ever.**

On 2026-07-03 the agent-side normalization silently zeroed out all 200 Outlier Pass
channels (NexLev's two tools return different schemas; the agent read the wrong field
names) and 12 qualifying channels never reached Notion. Nothing flagged it. That class
of bug is why the pipeline is now:

    You:       call NexLev tools  ->  save RAW responses verbatim to raw/*.json
    Script 1:  normalize_candidates.py  ->  schema mapping + filters + dedup -> candidates.json
    Script 2:  notion_writer.py         ->  exact Notion dedup by Channel ID + writes

If you ever find yourself extracting a field, renaming a key, or deciding whether a
channel qualifies — stop. That is the scripts' job.

## Step 0 — Setup

    mkdir -p raw
    rm -f raw/raw_*.json candidates.json

Compute the date 90 days ago (YYYY-MM-DD); call it CUTOFF below.

## Step 1 — Call NexLev tools, dump RAW output

For EVERY call below: take the tool's JSON response **exactly as returned** — the whole
response object, all fields, nothing renamed, nothing removed — and write it to the
stated file with the Write tool. If a call errors, retry once; if it still fails, write
`{"error": "<message>", "channels": []}` to that file and continue (the normalizer will
print a WARNING for the empty bucket — that's the honest signal).

**Large results spill to a file — copy it VERBATIM, do not retype the summary.**
A big NexLev response is delivered as an MCP envelope (a list of content blocks) and
the full payload may land in a `tool-results/*.txt` file rather than inline. Saving
that whole envelope verbatim to `raw/...json` is CORRECT — the normalizer unwraps the
envelope deterministically. What you must NEVER do is hand-transcribe the short
human-readable summary ("Found 85 channels...") as the raw file; that discards the
real channel JSON and every channel drops for a missing id. When in doubt, copy the
entire tool output byte-for-byte. If a small page returns few results inline, still
save the complete response object, not a paraphrase.

**Vidrush bucket** (tool: `search_niche_finder_channels`)
- Params: query `"*"`, isFaceless true, isMonetizationEnabled true, isShortsOnly false,
  channelCreatedAfter CUTOFF, minMonthlyViews 500000, minAvgVideoLength 600,
  maxAvgVideoLength 2700, limit 100.
- page 1 -> `raw/raw_vidrush_p1.json`
- page 2 -> `raw/raw_vidrush_p2.json`

**Outlier pass** (tool: `find_outlier_faceless_channels`)
- Params: outlierScore 1.5, limit 1000.
- -> `raw/raw_outlier.json`
- Do NOT try to fix its weird fields (numeric `id`, flat stats, no creation date).
  The normalizer knows this tool's schema. Dump it raw.

**Sleep bucket** (tool: `search_niche_finder_channels`, 5 queries x 2 pages)
- Queries: "sleep stories", "sleep meditation", "bedtime history documentary narration",
  "calm long-form sleep narration", "relaxing sleep documentary"
- Params per query: isFaceless true, isMonetizationEnabled true,
  channelCreatedAfter CUTOFF, minMonthlyViews 200000, minScore 0.35,
  minAvgVideoLength 600, maxAvgVideoLength 2400, limit 100, pages 1 and 2.
- Files: `raw/raw_sleep_q1_p1.json`, `raw/raw_sleep_q1_p2.json`, ...
  through `raw/raw_sleep_q5_p2.json`

**Sleep outlier pass** (tool: `find_outlier_faceless_channels`)
- Params: outlierScore 1.5, limit 1000.
- -> `raw/raw_sleep_outlier.json`
  (Same tool as the outlier pass; the normalizer keeps only sleep-tagged channels
  from this file. You do not filter it.)

File-prefix meanings (the normalizer routes by prefix — get these exact):
`raw_vidrush_*` = Vidrush Scan | `raw_outlier*` = Outlier Pass |
`raw_sleep_outlier*` = Sleep Scan (outlier tool) | `raw_sleep_*` = Sleep Scan (niche finder)

## Step 2 — Normalize (deterministic)

    pip install -r requirements.txt
    python normalize_candidates.py raw candidates.json

This unwraps the MCP envelope, maps both tool schemas to one shape, parses the `UC...`
id out of the outlier tool's `url` field, applies every filter (90-day age, 500K
global view floor, monetization, per-bucket length windows, sleep top-5 rule), dedupes,
and writes candidates.json. **Read its output.** If it prints any WARNING (a bucket
with 0 raw rows, or Outlier Pass losing 100% of its rows), report that as a problem in
your summary — do not gloss over it. If a large share of rows drop for a missing/bad
id, the script now EXITS NONZERO (exit 2) — that is a structural failure in the raw
dumps, never a quiet day; treat it as a hard FAILURE and notify.

## Step 3 — Write to Notion (deterministic)

    python notion_writer.py

Reads all existing Channel IDs from Notion, skips anything already there, writes only
genuinely new channels as real pages, prints real page ids. Leaves `Doability` blank
and sets Viral Flag automatically.

## Step 4 — Report honestly

Repeat both scripts' printed summaries (raw counts per bucket, drops per reason,
skipped, new written, failures). If either script exits nonzero, the run is a
FAILURE — say so; do not report success. "0 new channels" with clean warnings-free
output IS a valid success.

Send a push notification when — and only when — the run turns up something the owner
must act on: a script exited nonzero, any WARNING printed, or new channels were written
to Notion. A clean "0 new channels, no warnings" run needs no notification.

## Hard rules
- Do NOT call notion-create-pages or any Notion MCP write tool. notion_writer.py is
  the only writer.
- Do NOT touch the `Doability` field anywhere.
- Do NOT reshape tool output. Raw dumps only. (See THE ONE RULE.)
- Never report success unless BOTH scripts finished with exit code 0.
- DO NOT push anything to GitHub. Discovery + Notion writes only. Script fixes belong
  in manual commits by the owner. Delete raw/ and candidates.json at the end of the
  run so the repo working tree stays clean.
- Keep each Bash call to ONE simple command so the committed allowlist in
  `.claude/settings.json` can match it and the run stays unattended. No multi-line
  shell scripts, no inline comments, and no `VAR=value` assignments in a Bash call —
  those match no prefix rule and force a permission prompt. This routine's committed
  settings pre-approve `python`, `pip`, `cp`, `mkdir`, `rm`, `ls`, `cat`, `git status`,
  and the NexLev / Notion-read tools. If a command still prompts, the fix is to add a
  correctly-scoped `Bash(<cmd>:*)` rule to the committed `.claude/settings.json` and
  commit it — never rely on the "Always allow" button, which writes to
  `settings.local.json` that is thrown away when the ephemeral run container is
  reclaimed (that is why permissions never "stuck" between days).
