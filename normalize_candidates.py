#!/usr/bin/env python3
"""
normalize_candidates.py
-----------------------
The deterministic normalization layer of the Faceless Channel Tracker.

WHY THIS EXISTS: NexLev's two discovery tools return DIFFERENT schemas.
On 2026-07-03 the agent-side (LLM) normalization silently zeroed out all
200 Outlier Pass channels because it read `stats.monthlyViews` on rows
that only have flat `avgMonthlyViews` — 12 qualifying channels (one at
outlier 32.87) never reached Notion and nothing flagged it. Schema
mapping must never be done by the agent again. It happens HERE, in code.

The two schemas:

  search_niche_finder_channels          find_outlier_faceless_channels
  ------------------------------        -------------------------------
  ytChannelId        (top-level)        NO id field — parse UC... from `url`
                                        (top-level `id` is a NexLev DB row id. NEVER use it.)
  stats.monthlyViews                    avgMonthlyViews      (flat)
  stats.monthlyRevenue                  avgMonthlyRevenue    (flat)
  stats.subscribers                     subscribers          (flat)
  stats.avgVideoLength                  avgVideoLength       (flat)
  stats.rpm ({base,total})              rpm                  (flat number)
  isMonetizationEnabled                 isMonetized
  channelCreationDate                   daysSinceStart       (no date!)
  tags                                  categories

What this script does:
  1. Reads every raw_*.json file the agent dumped into raw/ (verbatim tool output).
  2. Normalizes each row to ONE canonical shape based on which tool produced it.
  3. Applies the per-bucket filters (see FILTERS below).
  4. Merges + dedupes by ytChannelId (highest outlierScore wins).
  5. Applies the Sleep top-5 rule.
  6. Writes candidates.json for notion_writer.py.
  7. Prints LOUD per-reason drop counts. A bucket that contributes 0 rows
     raw, or loses >90% of its rows to one filter, prints a WARNING —
     that is how today's class of bug becomes visible instead of silent.

File naming convention the agent must follow when dumping raw output
(one file per tool call, contents = the tool's JSON response, verbatim):

  raw/raw_vidrush_p1.json         search_niche_finder pages     -> Vidrush Scan
  raw/raw_vidrush_p2.json
  raw/raw_outlier.json            find_outlier results          -> Outlier Pass
  raw/raw_sleep_<anything>.json   sleep semantic query pages    -> Sleep Scan
  raw/raw_sleep_outlier.json      find_outlier results          -> Sleep Scan (sleep-tagged only)

Prefix decides the bucket AND which normalizer runs:
  raw_vidrush_*      -> niche-finder schema, bucket "Vidrush Scan"
  raw_outlier*       -> outlier schema,      bucket "Outlier Pass"
  raw_sleep_outlier* -> outlier schema,      bucket "Sleep Scan"  (checked FIRST)
  raw_sleep_*        -> niche-finder schema, bucket "Sleep Scan"

Run:  python normalize_candidates.py [raw_dir] [out_file]
      (defaults: raw/  candidates.json)

Exit codes: 0 = ok (even if 0 candidates survive — that can be a legitimately
quiet day). 1 = fatal (no raw files at all, unparseable file). Warnings for
suspicious-but-not-fatal conditions are printed with a "WARNING:" prefix.
"""

import glob
import json
import os
import re
import sys
from datetime import date, timedelta

# ---- Filters (single source of truth) ------------------------------------
FILTERS = {
    "max_age_days": 90,
    "min_monthly_views": 500_000,      # global floor, ALL buckets
    "vidrush_len": (600, 2700),        # 10-45 min (Vidrush Scan AND Outlier Pass)
    "sleep_len": (600, 2400),          # 10-40 min (Sleep Scan)
    "min_outlier_score_outlier_pass": 1.5,
    "sleep_top_n": 5,
    "sleep_always_keep_score": 3.0,    # outlier >= 3 AND age <= 45d always stays
    "sleep_always_keep_age": 45,
}

SLEEP_WORDS = {
    "sleep", "meditation", "calm", "bedtime", "relax", "relaxing",
    "asmr", "ambient", "lullaby", "rain sounds", "white noise",
}

UC_RE = re.compile(r"(UC[0-9A-Za-z_-]{22})")


def eprint(*args):
    print(*args, file=sys.stderr)


def parse_uc_from_url(url):
    """Extract a real YouTube channel id (UC + 22 chars) from a URL."""
    if not url:
        return None
    m = UC_RE.search(str(url))
    return m.group(1) if m else None


def valid_yt_id(cid):
    return bool(cid) and bool(re.fullmatch(r"UC[0-9A-Za-z_-]{22}", str(cid).strip()))


def to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def is_sleep_channel(ch):
    """True if the channel's tags/categories/title look sleep-related."""
    hay = []
    hay.extend(ch.get("tags") or [])
    hay.append(ch.get("title") or "")
    cat = ch.get("category")
    if isinstance(cat, dict):
        hay.append(cat.get("name") or "")
    elif isinstance(cat, str):
        hay.append(cat)
    text = " ".join(str(h).lower() for h in hay)
    return any(w in text for w in SLEEP_WORDS)


# ---- Normalizers: raw tool row -> canonical candidate shape ---------------
def normalize_niche_finder(raw, source):
    """search_niche_finder_channels row. ID comes from ytChannelId ONLY —
    never reconstructed from a URL (niche-finder URLs are sometimes null,
    and URL-rebuilding is what silently dropped whole buckets before)."""
    stats = raw.get("stats") or {}
    return {
        "ytChannelId": raw.get("ytChannelId"),
        "title": raw.get("title"),
        "channelCreationDate": raw.get("channelCreationDate"),
        "outlierScore": to_float(raw.get("outlierScore")),
        "discoverySource": source,
        "category": raw.get("category"),
        "tags": raw.get("tags") or [],
        "isMonetized": bool(raw.get("isMonetizationEnabled")),
        "stats": {
            "subscribers": stats.get("subscribers"),
            "monthlyViews": stats.get("monthlyViews"),
            "monthlyRevenue": stats.get("monthlyRevenue"),
            "avgVideoLength": stats.get("avgVideoLength"),
            "rpm": stats.get("rpm"),
        },
        "lastUploadedVideos": raw.get("lastUploadedVideos") or [],
    }


def normalize_outlier(raw, source):
    """find_outlier_faceless_channels row. Everything lives under different
    names, and the ONLY place the YouTube id exists is inside `url`."""
    days = raw.get("daysSinceStart")
    creation = None
    if days is not None:
        try:
            creation = (date.today() - timedelta(days=int(days))).isoformat()
        except (TypeError, ValueError):
            creation = None
    return {
        "ytChannelId": parse_uc_from_url(raw.get("url")),   # NEVER raw["id"]
        "title": raw.get("title"),
        "channelCreationDate": creation,
        "outlierScore": to_float(raw.get("outlierScore")),
        "discoverySource": source,
        "category": raw.get("category") or (
            {"name": (raw.get("categories") or [None])[0]} if raw.get("categories") else None
        ),
        "tags": raw.get("categories") or [],
        "isMonetized": bool(raw.get("isMonetized")),
        "stats": {
            "subscribers": raw.get("subscribers"),
            "monthlyViews": raw.get("avgMonthlyViews"),
            "monthlyRevenue": raw.get("avgMonthlyRevenue"),
            "avgVideoLength": raw.get("avgVideoLength"),
            "rpm": raw.get("rpm"),
        },
        "lastUploadedVideos": raw.get("lastUploadedVideos") or [],
    }


# ---- Raw file handling -----------------------------------------------------
def unwrap_mcp_envelope(payload):
    """Peel the MCP transport envelope off a raw tool dump, if present.

    MCP tool results are delivered as a list of content blocks, e.g.
    [{"type": "text", "text": "..."}]. For large NexLev responses the block
    that carries the data holds the ENTIRE tool payload as a JSON *string*
    (a dict like {"channels": [...]}), alongside a second block that is just
    a human-readable summary ("Found 85 channels..."). When the agent saves
    the tool result verbatim (exactly as THE ONE RULE demands), the file is
    this envelope — not the bare {"channels": [...]} dict the normalizers
    expect. On 2026-07-11 that mismatch made rows_of() treat the two
    envelope blocks as two "channels", both without an id, and the whole run
    silently produced 0 candidates.

    This function peels the envelope deterministically. It renames nothing,
    filters nothing, drops nothing — it only decodes the transport wrapper so
    the normalizers see the same dict the tool actually returned. If the
    payload is not an MCP envelope, it is returned unchanged.
    """
    is_envelope = (
        isinstance(payload, list)
        and payload
        and all(isinstance(b, dict) and "text" in b for b in payload)
    )
    if not is_envelope:
        return payload

    fallback = None
    for block in payload:
        text = block.get("text")
        if not isinstance(text, str):
            continue
        try:
            decoded = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue  # a plain-text summary block — skip it
        # Prefer the block that actually carries channel rows.
        if isinstance(decoded, dict) and any(
            isinstance(decoded.get(k), list)
            for k in ("channels", "results", "data", "items")
        ):
            return decoded
        if fallback is None:
            fallback = decoded
    return fallback if fallback is not None else payload


def rows_of(payload):
    """Tolerate the common envelope shapes a raw tool response can have."""
    payload = unwrap_mcp_envelope(payload)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("channels", "results", "data", "items"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def classify(fname):
    """Filename prefix -> (normalizer, discoverySource, bucket_key).
    Order matters: raw_sleep_outlier must match before raw_sleep."""
    base = os.path.basename(fname)
    if base.startswith("raw_sleep_outlier"):
        return normalize_outlier, "Sleep Scan", "sleep_outlier"
    if base.startswith("raw_sleep"):
        return normalize_niche_finder, "Sleep Scan", "sleep"
    if base.startswith("raw_outlier"):
        return normalize_outlier, "Outlier Pass", "outlier"
    if base.startswith("raw_vidrush"):
        return normalize_niche_finder, "Vidrush Scan", "vidrush"
    return None, None, None


def channel_age_days(creation_date):
    try:
        d = date.fromisoformat(str(creation_date)[:10])
        return (date.today() - d).days
    except (TypeError, ValueError):
        return None


# ---- Main pipeline ---------------------------------------------------------
def main():
    raw_dir = sys.argv[1] if len(sys.argv) > 1 else "raw"
    out_file = sys.argv[2] if len(sys.argv) > 2 else "candidates.json"

    files = sorted(glob.glob(os.path.join(raw_dir, "raw_*.json")))
    if not files:
        eprint(f"FATAL: no raw_*.json files found in '{raw_dir}/'. "
               f"The agent must dump verbatim tool output there first.")
        sys.exit(1)

    # -- Load + normalize ---------------------------------------------------
    normalized = []           # canonical rows, pre-filter
    bucket_raw_counts = {}    # how many raw rows each bucket contributed

    for f in files:
        norm_fn, source, bucket = classify(f)
        if norm_fn is None:
            eprint(f"WARNING: '{f}' doesn't match any known prefix "
                   f"(raw_vidrush/raw_outlier/raw_sleep/raw_sleep_outlier) — skipped.")
            continue
        try:
            with open(f) as fh:
                payload = json.load(fh)
        except (json.JSONDecodeError, OSError) as e:
            eprint(f"FATAL: could not parse '{f}': {e}")
            sys.exit(1)
        rows = rows_of(payload)
        bucket_raw_counts[bucket] = bucket_raw_counts.get(bucket, 0) + len(rows)
        for r in rows:
            if isinstance(r, dict):
                normalized.append((bucket, norm_fn(r, source)))

    print(f"Raw rows per bucket: {bucket_raw_counts or '(none)'}")
    for expected in ("vidrush", "outlier", "sleep"):
        if bucket_raw_counts.get(expected, 0) == 0:
            eprint(f"WARNING: bucket '{expected}' contributed 0 raw rows — "
                   f"a tool call likely failed or its output wasn't saved. Investigate.")

    # -- Per-row filters ------------------------------------------------------
    drops = {"missing_or_bad_id": 0, "too_old": 0, "no_creation_date": 0,
             "not_monetized": 0, "low_views": 0, "bad_length": 0,
             "low_outlier_score": 0, "outlier_is_sleep": 0,
             "sleep_outlier_not_sleep": 0}
    survivors = []

    for bucket, ch in normalized:
        cid = ch.get("ytChannelId")
        if not valid_yt_id(cid):
            drops["missing_or_bad_id"] += 1
            continue
        ch["ytChannelId"] = str(cid).strip()

        age = channel_age_days(ch.get("channelCreationDate"))
        if age is None:
            drops["no_creation_date"] += 1
            continue
        if age > FILTERS["max_age_days"]:
            drops["too_old"] += 1
            continue

        if not ch.get("isMonetized"):
            drops["not_monetized"] += 1
            continue

        views = to_int((ch.get("stats") or {}).get("monthlyViews"))
        if views < FILTERS["min_monthly_views"]:
            drops["low_views"] += 1
            continue

        length = to_float((ch.get("stats") or {}).get("avgVideoLength"))
        lo, hi = FILTERS["sleep_len"] if ch["discoverySource"] == "Sleep Scan" \
            else FILTERS["vidrush_len"]
        if length and not (lo <= length <= hi):
            drops["bad_length"] += 1
            continue

        if bucket == "outlier":
            if ch["outlierScore"] < FILTERS["min_outlier_score_outlier_pass"]:
                drops["low_outlier_score"] += 1
                continue
            if is_sleep_channel(ch):
                drops["outlier_is_sleep"] += 1   # belongs to Sleep bucket, don't double-tag
                continue
        elif bucket == "sleep_outlier":
            if ch["outlierScore"] < FILTERS["min_outlier_score_outlier_pass"]:
                drops["low_outlier_score"] += 1
                continue
            if not is_sleep_channel(ch):
                drops["sleep_outlier_not_sleep"] += 1
                continue

        survivors.append(ch)

    # -- Dedup by id, highest outlierScore wins -------------------------------
    by_id = {}
    for ch in survivors:
        cid = ch["ytChannelId"]
        if cid not in by_id or ch["outlierScore"] > by_id[cid]["outlierScore"]:
            by_id[cid] = ch
    deduped = list(by_id.values())

    # -- Sleep top-5 rule ------------------------------------------------------
    sleep = [c for c in deduped if c["discoverySource"] == "Sleep Scan"]
    other = [c for c in deduped if c["discoverySource"] != "Sleep Scan"]
    if len(sleep) > FILTERS["sleep_top_n"]:
        def always_keep(c):
            age = channel_age_days(c.get("channelCreationDate"))
            return (c["outlierScore"] >= FILTERS["sleep_always_keep_score"]
                    and age is not None and age <= FILTERS["sleep_always_keep_age"])
        keep = [c for c in sleep if always_keep(c)]
        rest = sorted((c for c in sleep if not always_keep(c)),
                      key=lambda c: c["outlierScore"], reverse=True)
        slots = max(0, FILTERS["sleep_top_n"] - len(keep))
        trimmed = len(sleep) - len(keep) - min(slots, len(rest))
        sleep = keep + rest[:slots]
        print(f"Sleep bucket: kept {len(sleep)} "
              f"({len(keep)} always-keep + {min(slots, len(rest))} by score), "
              f"trimmed {trimmed}")
    final = other + sleep

    # -- Report + sanity warnings ----------------------------------------------
    print(f"\nNormalized rows:  {len(normalized)}")
    for reason, n in drops.items():
        if n:
            print(f"  dropped ({reason}): {n}")
    print(f"After filters:    {len(survivors)}")
    print(f"After dedup:      {len(deduped)}")
    print(f"Final candidates: {len(final)}")

    for bucket in ("outlier",):
        raw_n = bucket_raw_counts.get(bucket, 0)
        out_n = sum(1 for c in final if c["discoverySource"] == "Outlier Pass")
        if raw_n >= 50 and out_n == 0:
            eprint(f"WARNING: Outlier Pass had {raw_n} raw rows but 0 survivors. "
                   f"That pattern previously meant a schema-mapping bug, not a quiet day. "
                   f"Check a raw row's field names before trusting this.")

    # -- Structural-failure tripwire ------------------------------------------
    # A missing/bad id is a STRUCTURAL drop, not a business-logic one: every
    # real channel has an id, so a channel can only lose its id if the raw
    # dump is malformed (wrong MCP envelope, a hand-transcribed summary
    # instead of verbatim JSON, or upstream schema drift). A quiet day drops
    # rows for too_old / low_views / not_monetized — never for missing id.
    # When missing id dominates, exit nonzero so the routine's "success
    # requires exit 0" rule turns this into a loud FAILURE instead of a
    # misleading "0 new channels" success (the exact 2026-07-11 silent bug).
    structural = drops["missing_or_bad_id"]
    if normalized and structural >= max(10, len(normalized) // 2):
        eprint(
            f"\nFATAL: {structural} of {len(normalized)} normalized rows were "
            f"dropped for a missing/bad channel id. That is a structural "
            f"failure in the raw dumps — wrong MCP envelope, a hand-written "
            f"summary saved instead of verbatim tool JSON, or schema drift — "
            f"NOT a quiet day. Refusing to write a misleadingly-empty "
            f"candidates.json. Inspect a raw_*.json file before rerunning."
        )
        sys.exit(2)

    # `isMonetized` was only needed for filtering; the writer doesn't use it.
    for c in final:
        c.pop("isMonetized", None)

    with open(out_file, "w") as fh:
        json.dump(final, fh, indent=2)
    print(f"\nWrote {len(final)} candidate(s) to {out_file}")


if __name__ == "__main__":
    main()
