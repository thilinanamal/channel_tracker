#!/usr/bin/env python3
"""
test_normalize.py — smoke tests for normalize_candidates.py

Guards the two failure modes that have actually bitten this pipeline:

  1. MCP envelope handling (2026-07-11): NexLev tool results arrive wrapped
     as [{"type":"text","text": "<summary>"}, {"type":"text","text":"<json>"}].
     Saved verbatim, that envelope must still yield channel rows — not two
     id-less "rows" that silently drop the entire run to 0 candidates.

  2. Structural-failure tripwire: when rows drop for missing/bad id (a
     structural fault, not a quiet day), the normalizer must exit NONZERO so
     the routine cannot report a false "0 new channels" success.

No pytest required. Run:  python tests/test_normalize.py
Exit 0 = all pass, 1 = a test failed.
"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
NORMALIZER = os.path.join(ROOT, "normalize_candidates.py")

sys.path.insert(0, ROOT)
import normalize_candidates as nc  # noqa: E402

RECENT = (date.today() - timedelta(days=20)).isoformat()

_failures = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        _failures.append(name)


def _materialize_fixtures(dest):
    """Copy the committed envelope fixtures into dest, injecting a recent
    creation date so the age filter never makes the test flaky over time."""
    for fn in ("raw_vidrush_p1.json", "raw_outlier.json"):
        with open(os.path.join(FIXTURES, fn)) as fh:
            content = fh.read().replace("__RECENT__", RECENT)
        with open(os.path.join(dest, fn), "w") as fh:
            fh.write(content)


def _run_normalizer(raw_dir):
    out = os.path.join(raw_dir, "candidates.json")
    proc = subprocess.run(
        [sys.executable, NORMALIZER, raw_dir, out],
        capture_output=True, text=True,
    )
    candidates = []
    if os.path.exists(out):
        with open(out) as fh:
            candidates = json.load(fh)
    return proc.returncode, candidates, proc.stdout + proc.stderr


def test_unwrap_unit():
    print("test_unwrap_envelope (unit):")
    with open(os.path.join(FIXTURES, "raw_vidrush_p1.json")) as fh:
        envelope = json.load(fh)
    unwrapped = nc.unwrap_mcp_envelope(envelope)
    check("envelope unwraps to a dict", isinstance(unwrapped, dict))
    check("unwrapped dict carries channels list",
          isinstance(unwrapped.get("channels"), list))
    rows = nc.rows_of(envelope)
    check("rows_of returns the 2 real channels, not envelope blocks",
          len(rows) == 2, f"got {len(rows)}")
    check("rows have real ytChannelId",
          all(r.get("ytChannelId", "").startswith("UC") for r in rows))

    # A bare dict (no envelope) must pass through untouched.
    bare = {"channels": [{"ytChannelId": "UC" + "x" * 22}]}
    check("bare dict passes through unchanged",
          nc.rows_of(bare) == bare["channels"])

    # An error dump stays a 0-row bucket (honest empty signal).
    err = {"error": "boom", "channels": []}
    check("error dump yields 0 rows", nc.rows_of(err) == [])


def test_healthy_run():
    print("test_healthy_run (end-to-end, exit 0 + candidates):")
    with tempfile.TemporaryDirectory() as d:
        _materialize_fixtures(d)
        code, candidates, log = _run_normalizer(d)
        check("exit code 0", code == 0, f"exit {code}\n{log}")
        check("produced >= 1 candidate from envelope fixtures",
              len(candidates) >= 1, f"got {len(candidates)}")
        check("every candidate has a UC id",
              all(c["ytChannelId"].startswith("UC") for c in candidates))


def test_structural_tripwire():
    print("test_structural_tripwire (malformed dump -> exit 2):")
    with tempfile.TemporaryDirectory() as d:
        # 12 channels with NO id: a structural fault (schema drift / a summary
        # saved instead of verbatim JSON), not a quiet day. Must exit nonzero.
        idless = [{"title": f"No Id {i}", "isMonetizationEnabled": True,
                   "channelCreationDate": RECENT,
                   "stats": {"monthlyViews": 900000, "avgVideoLength": 1200}}
                  for i in range(12)]
        payload = {"channels": idless}
        with open(os.path.join(d, "raw_vidrush_p1.json"), "w") as fh:
            json.dump([{"type": "text", "text": json.dumps(payload)}], fh)
        code, candidates, log = _run_normalizer(d)
        check("exit code is nonzero (tripwire fired)", code != 0, f"exit {code}")
        check("did not write a misleading candidates.json",
              len(candidates) == 0, f"got {len(candidates)}")


def main():
    test_unwrap_unit()
    test_healthy_run()
    test_structural_tripwire()
    print()
    if _failures:
        print(f"FAILED: {len(_failures)} check(s): {', '.join(_failures)}")
        sys.exit(1)
    print("All normalize_candidates smoke tests passed.")


if __name__ == "__main__":
    main()
