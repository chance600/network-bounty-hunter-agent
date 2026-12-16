# Spike: Waste Network on the ranked-intro agent

Pinned HEAD before any edit: `2c6fc2563325347be4ae73caa1e97005343d95a0` (`main`, "Add Revenue Acceleration Playbook - 90-day path to $10K/month").

This is a spike. Nothing was deployed, nothing was emailed, and no Google Cloud project was created.

## Secrets scan (before edits)

Searched the tree at that SHA with ripgrep for AWS access-key IDs, Google API keys (`AIza`), OpenAI-style `sk-` keys, Slack `xox` tokens, GitHub `ghp_` / `github_pat_` tokens, PEM private keys, JWT-shaped strings, and assignments of `password`, `api_key`, or `secret` to a quoted value. No live secret values. Hits were names and placeholders only:

| File | Pattern |
| --- | --- |
| `.github/workflows/linkedin_monitor.yml` | GitHub Actions references `secrets.GOOGLE_CLOUD_PROJECT` and `secrets.PERPLEXITY_API_KEY` |
| `README.md` | Placeholder `GOOGLE_CLOUD_PROJECT="your-project-id"` |
| `docs/USAGE_GUIDE.md` | Placeholders `your-project-id`, `your-perplexity-api-key` |
| `docs/OUTPUT_AND_NOTIFICATIONS.md` | Placeholder `SMTP_PASSWORD=your-app-password` |
| `docs/IMPLEMENTATION_PLAN.md` | Planned filename `secrets.tf` (that file is not in the repo) |
| `app/agent.py` (at the pin) | Sets `GOOGLE_CLOUD_PROJECT` from `google.auth.default()`, no literal key |
| `automation/linkedin_monitor.py` | Reads `PERPLEXITY_API_KEY` from the environment |

A second pass on this branch found the same placeholders. Fixture emails are `@example.com` and phones are `555-` numbers.

## What changed

The pinned agent is a keyword matcher over five packaging contacts, plus an ADK `Agent` on `gemini-2.5-flash` that calls `google.auth.default()` at import. `PipelineCard` and `MessageDraft` existed and were unused. `app/__init__.py` imported `Need` and `OpportunitySummary`, which are not defined.

On this branch:

- `data/waste_network_fixtures.json` replaces that mock list with 20 fictional contacts (dairy processors, haulers, digesters, feed buyers, compost buyers). Field shape (`sector`, `sub_sector`, `city`, `state`, `zip_code`, `lat`, `lng`, `waste_tons_yr`, `search_index`) follows [Waste-map](https://github.com/chance600/Waste-map). Outlet sub-sectors are an extension. Names, emails, and phones are fictional. Waste-map's real brand names were not copied.
- `NBH_OFFLINE=1` skips Application Default Credentials and does not construct the ADK agent.
- The tools now parse a waste-outlet ask, score stream / outlet type / state / capacity, write an email draft, build a follow-up calendar, and build a pipeline board. Cards stay in `drafted`, `candidates`, or `backlog`.
- `app/stub_llm.py` calls those tools in the order the agent instruction describes. `scripts/spike_waste_network.py` is the runner.
- Full machine output is `spike/samples.json`. Checks in that file passed (`checks_passed: true`). `emails_sent` is 0.

`google` / `google.adk` do not import here (`ModuleNotFoundError`). Vertex was not called.

## Reproduce

From the repo root, with Python 3.12 and `pydantic>=2.7` (already listed in `requirements.txt`). Do not install the Google packages and do not set a project id.

```bash
NBH_OFFLINE=1 python3 scripts/spike_waste_network.py --as-of 2026-12-16 --samples --out spike/samples.json
```

Exit code 0 prints `CHECKS PASSED`.

## What a real model would need

The stub is not a model. A live run of `root_agent` still needs:

- `google-adk`, `google-cloud-aiplatform`, and `google-auth`
- a Google Cloud project with the Vertex AI API enabled
- Application Default Credentials that can call Vertex (`roles/aiplatform.user`)
- `GOOGLE_CLOUD_PROJECT` (from those credentials), `GOOGLE_CLOUD_LOCATION=global`, `GOOGLE_GENAI_USE_VERTEXAI=True`
- model id already in code: `gemini-2.5-flash`
- the instruction and tool docstrings in `app/agent.py`

No SMTP, LinkedIn, or Perplexity key. Do not add a send tool.

The model would be the router and the writer. It would have to judge acid whey (low pH, high BOD), permits, and that a hauler is not a sink. The stub uses fixed weights instead.

## Output samples

Ask used for the best case: `find outlets for 10k gal/week of acid whey in Wisconsin`. Parsed as acid whey, 10000 gal/week, WI. All 20 fixtures ranked. Board: 5 drafted, 8 candidates, 7 backlog.

**Best.** Rank 1, score 0.98, stage `drafted`. Annika Solberg, Black Earth Digester, Black Earth, WI. Breakdown: stream 0.25, digester 0.25, Wisconsin 0.30, capacity 0.12 (26,000 gal/week), relationship 0.064. Follow-up dates: 2026-12-16 review draft, 2026-12-20 follow-up 1, 2026-12-27 follow-up 2, 2027-01-06 close or book a call. Those later dates are reminders. The card stays `drafted`.

```
Subject: acid whey: 10,000 gal/week in WI

Hi Annika,

Waste Network is brokering 10,000 gal/week of acid whey in WI. Black Earth Digester in Black Earth, WI is on our fixture list as an Anaerobic Digester.

Anaerobic Digester in Black Earth, WI. Fixture accepts acid whey, dairy by-product. Capacity 26,000 gal/week vs asked 10,000. Score is a fixture heuristic, not a chemistry or permit check.

Would you have 20 minutes for a fit call about whether you can receive this stream? I have you at annika.solberg@example.com and 555-010-1001.

DRAFT ONLY. This note was not sent.
```

Ranks 2–5 are also Wisconsin and drafted: Mara Ellison (digester, 0.96), Helen Voss (whey buyer, 0.90), Owen Brant (digester, 0.88, only 9,000 gal/week), Priya Nand (feed, 0.85).

**Typical.** Ask: `need a hauler for dairy processor by-products near Dubuque Iowa`. Rank 1, score 0.72, `drafted`: Kelly Moss, Driftless Cross-State Cartage, Dubuque, IA, liquid hauler. Subject: `dairy by-product in IA`. The note asks if they can haul, and it is marked draft only. Same four follow-up dates. Ranks 2–3 are other haulers. Rank 4 is still drafted: Frank Nguyen, an Iowa digester, score 0.52, because "in Iowa" plus a dairy accept outweighs the hauler weight. That is a blunt heuristic, not a dispatcher.

**Weakest.** The README's packaging ask: `Looking for a sustainable packaging supplier for food products in San Francisco`. Mode stays the old tag matcher. Result: no matches, no drafts, empty board, summary "No connector opportunities found." The fixture file has no packaging contacts. On the whey board the bottom row is the weak outlet, not an empty parse: Riley Santos, Gulf Compost Co-op, Lakeland, FL, score 0.05, `backlog`. The fixture accepts food waste solids, and Florida adds no geo score.

The shipped drafter, still in `generate_intro_message`, writes this for Annika: "I came across someone on LinkedIn who's looking for help with acid whey, dairy by-product - right up your alley!" It never mentions 10,000 gal/week, Wisconsin, or that the note must not be sent.

## What broke or was missing

- Importing `app.agent` without `NBH_OFFLINE=1` calls `google.auth.default()`. This machine has no `google` package and no Vertex credentials. The ADK chat path was not run.
- `automation/linkedin_monitor.py` imports `LinkedInPost`, which is not in `app.models`, and it calls Perplexity when a key is present. Not used here.
- `NeedSpec.objective_type` has no outlet or broker value. The stub stored `partner`.
- `lat` / `lng` are stored and ignored. "In Wisconsin" is a state flag, not miles.
- A 9,000 gal/week digester still scores 0.88 against a 10,000 gal/week ask. The capacity gap is only 0.07 points.
- A hauler-specific ask still drafts an in-state digester.
- No pH, BOD, permit, tip fee, or contract status. Accepting "acid whey" is a fixture flag.
- `recency_score` on `RankedContact` stays at the model default. Fixtures have no last-touch date.
- Replacing the mock database drops the original packaging demo on the floor. That is the empty San Francisco run.
- There is no send path. That is intentional.

## Verdict

**Park.** The pipeline shape fits Waste Network (rank outlets, draft a note, schedule a follow-up, show a board), but only after this fixture swap and only as a local heuristic; the shipped agent does not understand acid whey and will not start without Vertex.
