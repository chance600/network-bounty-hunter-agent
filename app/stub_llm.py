"""Deterministic stand-in for the Gemini tool-calling loop.

The live agent in app.agent is a google.adk Agent on model gemini-2.5-flash.
This module calls the same tool functions in the order that agent's instruction
asks for. It does not call Vertex, and it does not send email or chat messages.

A real model run needs all of the following:

- Packages from requirements.txt: google-adk, google-cloud-aiplatform, google-auth.
  They are not installed for this spike.
- A Google Cloud project with the Vertex AI API enabled. Do not create one for this spike.
- Application Default Credentials that can call Vertex, from
  `gcloud auth application-default login` or a service account with
  roles/aiplatform.user. Do not log in for this spike.
- Environment, set by app.agent only when NBH_OFFLINE is unset:
  GOOGLE_CLOUD_PROJECT taken from the ADC project id,
  GOOGLE_CLOUD_LOCATION=global,
  GOOGLE_GENAI_USE_VERTEXAI=True.
- The model id already written on the Agent: gemini-2.5-flash.
- The system instruction and tool docstrings in app.agent. The model is the
  router and the writer. Scoring and drafts can stay in the tools.
- No email, LinkedIn, or Perplexity credential. Do not add a send tool.
  Pipeline cards stay in drafted, candidates, or backlog.

What this stub decides with rules, and a model would have to judge instead:

- Stream, weekly gallons, US state, and whether the ask names hauler, digester,
  feed, or compost.
- Fixed acid-whey weights: digester, then a whey buyer, feed, hauler, compost,
  then generators. State match is a flag, not miles.
- Template sentences. A model should write the note and should know that acid
  whey is acidic and high-BOD, that a hauler is not a sink, and that a compost
  yard that takes solids is a weak outlet for a liquid.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime

os.environ.setdefault("NBH_OFFLINE", "1")

from app.agent import (
    MY_CONTACTS,
    build_follow_up_schedule,
    build_pipeline_board,
    create_opportunity_summary,
    extract_need_from_post,
    find_matching_contacts,
    generate_intro_message,
    generate_outreach_draft,
)
from app.models import NeedSpec

REAL_MODEL_NEEDS = [
    "Python packages google-adk, google-cloud-aiplatform, and google-auth (requirements.txt). Not installed here.",
    "A Google Cloud project with the Vertex AI API enabled. This spike does not create one.",
    "Application Default Credentials with permission to call Vertex (roles/aiplatform.user). This spike does not authenticate.",
    "Env when NBH_OFFLINE is unset: GOOGLE_CLOUD_PROJECT from the ADC project, GOOGLE_CLOUD_LOCATION=global, GOOGLE_GENAI_USE_VERTEXAI=True.",
    "Model id hardcoded on the Agent: gemini-2.5-flash.",
    "The Agent instruction and tool docstrings in app/agent.py. The model routes tools and would write prose; the tools do the local scoring.",
    "No SMTP, LinkedIn, or Perplexity key. Drafts only. Do not add a send tool.",
]


def _need_id(ask: str) -> str:
    return "need-" + hashlib.sha256(ask.encode()).hexdigest()[:12]


def _probe(module_name: str) -> str:
    try:
        __import__(module_name)
    except Exception as exc:  # import error or a package that fails on import
        return f"unavailable ({type(exc).__name__}: {exc})"
    return "importable"


def run_offline_pipeline(ask: str, as_of: str = "2026-12-16", top_drafts: int = 5) -> dict:
    """Run extract, rank, draft, summary, schedule, and board. Sends nothing."""
    need_json = extract_need_from_post(ask, author_name="Waste Network")
    need = json.loads(need_json)
    need_spec = NeedSpec(
        id=_need_id(ask),
        created_at=datetime.strptime(as_of, "%Y-%m-%d"),
        raw_input=ask,
        # NeedSpec has no "broker" or "outlet" objective. "partner" is the closest literal.
        objective_type="partner",
        target_persona={
            "industry": ["dairy waste"],
            "company_type": ["digester", "hauler", "feed", "compost", "whey buyer"],
        },
        geography=need.get("geography") or [],
        keywords_must=need.get("keywords") or [],
        ask_shape="20-min fit call, draft only",
    )
    matches_json = find_matching_contacts(need_json, top_n=len(MY_CONTACTS) or 20)
    matches = json.loads(matches_json)
    matches["need_spec_id"] = need_spec.id

    drafted_rows = []
    for match in matches["matches"]:
        if len(drafted_rows) >= top_drafts:
            break
        # Below 0.40 the board would call this backlog. Do not draft it.
        if match.get("match_score", 0) < 0.40:
            continue
        drafted_rows.append(json.loads(generate_outreach_draft(json.dumps(match), need_json)))

    legacy_intro = None
    if matches["matches"]:
        legacy_intro = generate_intro_message(json.dumps(matches["matches"][0]), to_poster=False)

    summary_payload = dict(matches)
    summary_payload["matches"] = matches["matches"][:5]
    summary = create_opportunity_summary(json.dumps(summary_payload))

    schedule_payload = {"matches": matches["matches"][: len(drafted_rows)]}
    schedule = json.loads(build_follow_up_schedule(json.dumps(schedule_payload), as_of=as_of))
    board = json.loads(
        build_pipeline_board(json.dumps(matches), json.dumps(drafted_rows), as_of=as_of)
    )

    stages = [card["stage"] for card in board["cards"]]
    return {
        "ask": ask,
        "as_of": as_of,
        "fixture_count": len(MY_CONTACTS),
        "need": need,
        "need_spec": need_spec.model_dump(mode="json"),
        "need_spec_note": "objective_type is partner because the model has no outlet or broker value.",
        "ranked_contacts": matches,
        "drafts": drafted_rows,
        "legacy_intro_for_top_match": legacy_intro,
        "summary": summary,
        "follow_up_schedule": schedule,
        "pipeline_board": board,
        "emails_sent": 0,
        "messages_sent": 0,
        "stages_used": sorted(set(stages)),
    }


def runtime_probe() -> dict:
    return {
        "nbh_offline": os.environ.get("NBH_OFFLINE"),
        "google_adk": _probe("google.adk"),
        "google_auth": _probe("google.auth"),
        "vertex_called": False,
        "perplexity_called": False,
    }
