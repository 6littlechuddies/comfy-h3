#!/usr/bin/env python3
"""Push rejected sets from an Antigravity parallel QA audit (qa_results.json) into H3 Studio's
'To Be Fixed on Queue' (/studio-api/qa-queue/add) so Studio automatically rebuilds flagged cutouts,
regenerates ONLY rejected slots after Waves finish, and stitches labeled fix sample sheets.

Usage:
  python scripts/qa_push_to_studio.py --qa-json qa_results.json --studio http://<ip>:<port>
  python scripts/qa_push_to_studio.py --qa-json qa_results.json --out qa_fix_queue_seed.json
"""
import argparse
import base64
import json
import sys
import urllib.request
from pathlib import Path


def build_queue_items(qa_payload: dict, include_borderline: bool = False) -> list[dict]:
    items: list[dict] = []
    for s in qa_payload.get("sets") or []:
        bad = [
            it for it in (s.get("items") or [])
            if it.get("action") in ("REGEN", "DROP_TRASH")
            or (include_borderline and it.get("verdict") == "BORDERLINE")
        ]
        if not bad:
            continue
        slots = sorted({int(it["index"]) for it in bad if str(it.get("index", "")).isdigit()})
        defects = sorted({str(d).strip().lower() for it in bad for d in (it.get("defects") or []) if d})
        reasons = [
            f"#{it['index']} ({it.get('verdict', 'FAIL')}): {it.get('fixNote') or str(it.get('visualObservation', ''))[:95]}"
            for it in bad
        ]
        blob = " ".join(defects + reasons).lower()
        rebuild = any(k in blob for k in ("white_gloves", "glove", "outfit_hallucination", "dust", "cutout", "lingerie_over_shirt"))
        items.append({
            "char_name": s.get("character", ""),
            "set_key": s.get("setKey", ""),
            "set_id": s.get("setId"),
            "slots": slots,
            "defects": defects,
            "reason": " | ".join(reasons)[:390],
            "fix_note": "; ".join(dict.fromkeys(str(it.get("fixNote", "")) for it in bad if it.get("fixNote")))[:380],
            "rebuild_cutout": rebuild,
            "sample_mode": True,
            "source": "qa_agent",
        })
    return items


def main() -> int:
    ap = argparse.ArgumentParser(description="Export or push QA audit rejections to H3 Studio QA Fix Queue.")
    ap.add_argument("--qa-json", required=True, help="Path to qa_results.json produced by parallel QA workflow")
    ap.add_argument("--studio", help="H3 Studio base URL (ALWAYS http://, e.g. http://213.149.44.170:16753)")
    ap.add_argument("--user", default="admin", help="Studio Basic Auth username (default: admin)")
    ap.add_argument("--password", default="123", help="Studio Basic Auth password (default: 123)")
    ap.add_argument("--out", help="Optional path to write standalone qa_fix_queue_seed.json")
    ap.add_argument("--include-borderline", action="store_true", help="Also queue BORDERLINE items")
    args = ap.parse_args()

    qa_data = json.loads(Path(args.qa_json).read_text(encoding="utf-8"))
    items = build_queue_items(qa_data, include_borderline=args.include_borderline)
    payload = {"items": items}
    print(f"Prepared {len(items)} rejected set(s) ({sum(len(x['slots']) for x in items)} rejected slots).")

    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"Saved seed JSON to {args.out}")

    if args.studio:
        base = args.studio.rstrip("/")
        if base.startswith("https://"):
            print("WARNING: H3 Studio rentals run HTTP (not HTTPS); use http://...", file=sys.stderr)
        url = f"{base}/studio-api/qa-queue/add"
        tok = base64.b64encode(f"{args.user}:{args.password}".encode()).decode()
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Basic {tok}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        print(f"Studio QA Fix Queue updated: +{res.get('added', 0)} added, {res.get('merged', 0)} merged (total queued: {res.get('counts', {}).get('queued', '?')}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
