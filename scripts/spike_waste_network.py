#!/usr/bin/env python3
"""Offline Waste Network spike runner.

Uses the deterministic stub in place of Gemini. Prints a short board and
writes the full JSON. Does not send email or call Google Cloud.

Reproduce from the repo root:

    NBH_OFFLINE=1 python3 scripts/spike_waste_network.py --as-of 2026-12-16 --samples --out spike/samples.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ["NBH_OFFLINE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.stub_llm import REAL_MODEL_NEEDS, run_offline_pipeline, runtime_probe

PRIMARY_ASK = "find outlets for 10k gal/week of acid whey in Wisconsin"
TYPICAL_ASK = "need a hauler for dairy processor by-products near Dubuque Iowa"
WEAK_ASK = "Looking for a sustainable packaging supplier for food products in San Francisco"

SAMPLE_ASKS = [
    ("best", PRIMARY_ASK),
    ("typical", TYPICAL_ASK),
    ("weakest", WEAK_ASK),
]


def _check_contacts(run: dict, errors: list[str], label: str) -> None:
    matches = run["ranked_contacts"]["matches"]
    for match in matches:
        contact = match["contact"]
        email = contact.get("email") or ""
        phone = contact.get("phone") or ""
        if not email.endswith("@example.com"):
            errors.append(f"{label}: {contact['id']} email is not example.com")
        if not phone.startswith("555-"):
            errors.append(f"{label}: {contact['id']} phone is not a 555 number")
    for card in run["pipeline_board"]["cards"]:
        if card["stage"] == "sent" or "sent" in card["stage"]:
            errors.append(f"{label}: card {card['id']} stage is {card['stage']}")
        if "do_not_send" not in card["status_tags"]:
            errors.append(f"{label}: card {card['id']} missing do_not_send")
    if run["emails_sent"] != 0 or run["messages_sent"] != 0:
        errors.append(f"{label}: a send counter is non-zero")
    for draft in run["drafts"]:
        if "DRAFT ONLY" not in draft["draft"]["body"]:
            errors.append(f"{label}: draft {draft['contact_id']} missing DRAFT ONLY")


def check_samples(runs: dict[str, dict]) -> list[str]:
    errors: list[str] = []
    best = runs["best"]
    typical = runs["typical"]
    weakest = runs["weakest"]

    if best["fixture_count"] != 20:
        errors.append(f"expected 20 fixtures, found {best['fixture_count']}")
    if best["need"].get("volume_gal_week") != 10000:
        errors.append(f"volume parsed as {best['need'].get('volume_gal_week')}")
    if best["need"].get("geography") != ["WI"]:
        errors.append(f"geography parsed as {best['need'].get('geography')}")
    if best["need"].get("stream") != "acid whey":
        errors.append(f"stream parsed as {best['need'].get('stream')}")
    if best["ranked_contacts"]["total_candidates"] != 20:
        errors.append("best run did not rank the full fixture list")
    top = best["ranked_contacts"]["matches"][0]["contact"]
    if top["state"] != "WI" or "Digester" not in (top.get("sub_sector") or ""):
        errors.append(f"top match was {top['name']} {top.get('sub_sector')} {top.get('state')}")
    if len(best["drafts"]) < 3:
        errors.append("best run drafted fewer than 3 notes")
    if not best["follow_up_schedule"]["items"]:
        errors.append("best run has an empty follow-up schedule")
    if best["follow_up_schedule"]["items"][0]["steps"][0]["date"] != best["as_of"]:
        errors.append("follow-up day 0 is not the as-of date")
    _check_contacts(best, errors, "best")

    typical_top = typical["ranked_contacts"]["matches"][0]["contact"]
    if typical_top["state"] != "IA" or "Hauler" not in (typical_top.get("sub_sector") or ""):
        errors.append(
            f"typical top was {typical_top['name']} {typical_top.get('sub_sector')} {typical_top.get('state')}"
        )
    _check_contacts(typical, errors, "typical")

    if weakest["ranked_contacts"]["total_found"] != 0:
        errors.append(f"packaging ask returned {weakest['ranked_contacts']['total_found']} matches")
    if weakest["drafts"]:
        errors.append("packaging ask produced drafts")
    if weakest["need"].get("mode") == "waste_outlet":
        errors.append("packaging ask was classified as a waste outlet ask")
    return errors


def _print_run(label: str, run: dict) -> None:
    need = run["need"]
    print(f"\n=== {label}: {run['ask']}")
    print(
        "need:"
        f" mode={need.get('mode', 'legacy')}"
        f" stream={need.get('stream')}"
        f" volume={need.get('volume_gal_week')}"
        f" geography={need.get('geography')}"
    )
    print(f"{'rank':<5}{'score':<8}{'stage':<12}contact")
    stages = {card["contact_id"]: card["stage"] for card in run["pipeline_board"]["cards"]}
    for index, match in enumerate(run["ranked_contacts"]["matches"], start=1):
        contact = match["contact"]
        stage = stages.get(contact["id"], "-")
        print(
            f"{index:<5}{match['match_score']:<8.2f}{stage:<12}"
            f"{contact['name']} — {contact['company']} — {contact.get('location')} — {contact.get('sub_sector')}"
        )
    print(f"stage counts: {run['pipeline_board']['stage_counts']}")
    print(f"emails_sent={run['emails_sent']} messages_sent={run['messages_sent']}")
    if run["follow_up_schedule"]["items"]:
        first = run["follow_up_schedule"]["items"][0]
        dates = ", ".join(f"{step['date']} {step['planned_stage']}" for step in first["steps"])
        print(f"follow-up for {first['name']}: {dates}")
    if run["drafts"]:
        draft = run["drafts"][0]["draft"]
        print(f"top draft subject: {draft['subject']}")
        print(draft["body"])
    else:
        print("no drafts")
        print(run["summary"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Waste Network fixture spike")
    parser.add_argument("ask", nargs="?", help="One ask to run. Omit with --samples.")
    parser.add_argument("--as-of", default="2026-12-16")
    parser.add_argument("--out", default="", help="Write the full JSON result here")
    parser.add_argument("--samples", action="store_true", help="Run best, typical, and weakest asks")
    parser.add_argument("--top-drafts", type=int, default=5)
    args = parser.parse_args()

    if args.samples:
        labeled = SAMPLE_ASKS
    else:
        labeled = [("ask", args.ask or PRIMARY_ASK)]

    runs = {}
    for label, ask in labeled:
        runs[label] = run_offline_pipeline(ask, as_of=args.as_of, top_drafts=args.top_drafts)
        _print_run(label, runs[label])

    errors = check_samples(runs) if args.samples else []
    payload = {
        "pinned_base_sha": "2c6fc2563325347be4ae73caa1e97005343d95a0",
        "llm": "deterministic-stub",
        "real_model_requirements": REAL_MODEL_NEEDS,
        "runtime": runtime_probe(),
        "emails_sent": 0,
        "checks_passed": not errors,
        "check_errors": errors,
        "runs": runs,
    }
    text = json.dumps(payload, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n")
        print(f"\nwrote {out}")
    if errors:
        print("\nCHECKS FAILED")
        for error in errors:
            print(f"- {error}")
        return 1
    if args.samples:
        print("\nCHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
