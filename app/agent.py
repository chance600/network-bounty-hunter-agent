"""Network Bounty Hunter Agent - Connector Matchmaking System.

Monitors LinkedIn posts for needs, matches them with your contacts, facilitates intros.

Offline spike: set NBH_OFFLINE=1 before importing this module. That skips
Application Default Credentials and the Gemini agent, and loads the fictional
Waste Network fixture file instead of calling Vertex.
"""
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

try:
    from app.models import Contact, MessageDraft, PipelineCard, RankedContact
except ImportError:  # running as a top-level module from the app/ directory
    from models import Contact, MessageDraft, PipelineCard, RankedContact

# US states this spike knows how to read out of an ask. Neighbors are used
# only as a coarse bonus. This is not a mileage calculation.
STATE_NAMES = {
    "wisconsin": "WI",
    "minnesota": "MN",
    "iowa": "IA",
    "illinois": "IL",
    "michigan": "MI",
    "indiana": "IN",
    "missouri": "MO",
    "california": "CA",
    "florida": "FL",
    "texas": "TX",
    "oregon": "OR",
    "nevada": "NV",
    "arizona": "AZ",
    "georgia": "GA",
    "alabama": "AL",
    "oklahoma": "OK",
    "louisiana": "LA",
    "new mexico": "NM",
    "arkansas": "AR",
    "north dakota": "ND",
    "south dakota": "SD",
}
NEIGHBORS = {
    "WI": {"MN", "IA", "IL", "MI"},
    "MN": {"WI", "IA", "ND", "SD"},
    "IA": {"WI", "MN", "IL", "MO"},
    "IL": {"WI", "IA", "IN", "MO"},
    "MI": {"WI", "IN"},
    "CA": {"OR", "NV", "AZ"},
    "FL": {"GA", "AL"},
    "TX": {"OK", "LA", "NM", "AR"},
}
# Weights for a generic "find outlets for acid whey" ask. Parts are meant to
# sum to at most 1 with the stream, geo, capacity, and relationship terms.
ACID_WHEY_OUTLET_WEIGHTS = {
    "digester": 0.25,
    "whey_buyer": 0.20,
    "feed": 0.16,
    "hauler": 0.12,
    "compost": 0.05,
    "generator": 0.02,
}
STREAM_EXACT = 0.25
STREAM_RELATED = 0.14
GEO_SAME = 0.30
GEO_NEIGHBOR = 0.12
CAPACITY_FITS = 0.12
CAPACITY_PARTIAL = 0.05
RELATIONSHIP_WEIGHT = 0.08


def _fixture_path() -> Path:
    override = os.environ.get("NBH_CONTACTS")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "data" / "waste_network_fixtures.json"


def load_contacts(path: Path | None = None) -> list[Contact]:
    """Load fixture contacts. Emails must be example.com and phones must be 555."""
    path = path or _fixture_path()
    rows = json.loads(path.read_text())
    contacts: list[Contact] = []
    for row in rows:
        email = row.get("email") or ""
        phone = row.get("phone") or ""
        if not email.endswith("@example.com"):
            raise ValueError(f"{row.get('id')} email must end with @example.com")
        if not re.fullmatch(r"555-\d{3}-\d{4}", phone):
            raise ValueError(f"{row.get('id')} phone must look like 555-010-1001")
        contacts.append(Contact(**row))
    return contacts


MY_CONTACTS = load_contacts()


def _parse_volume_gal_week(text: str) -> int | None:
    match = re.search(
        r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k)?\s*gal(?:lons)?\s*/?\s*(?:per\s+)?week",
        text,
    )
    if not match:
        return None
    number = float(match.group(1).replace(",", ""))
    if match.group(2):
        number *= 1000
    return int(number)


def _parse_states(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    lower = text.lower()
    for name, abbr in STATE_NAMES.items():
        match = re.search(rf"\b{re.escape(name)}\b", lower)
        if match:
            found.append((match.start(), abbr))
    for abbr in sorted(set(STATE_NAMES.values())):
        match = re.search(rf"\b{abbr}\b", text)
        if match:
            found.append((match.start(), abbr))
    found.sort()
    states: list[str] = []
    for _, abbr in found:
        if abbr not in states:
            states.append(abbr)
    return states


def _is_waste_ask(text: str) -> bool:
    markers = (
        "whey",
        "dairy",
        "digester",
        "biogas",
        "anaerobic",
        "hauler",
        "haul",
        "compost",
        "by-product",
        "byproduct",
        "outlet",
        "animal feed",
        "feed buyer",
    )
    return any(marker in text for marker in markers)


def _outlet_weights(text: str, stream: str | None) -> dict[str, float]:
    """Named outlet words narrow the ask. A bare outlet search uses the whey table."""
    named = []
    if re.search(r"\bhaulers?\b|\bhaul\b", text):
        named.append("hauler")
    if re.search(r"\bdigesters?\b|\bbiogas\b|\banaerobic\b", text):
        named.append("digester")
    if "compost" in text:
        named.append("compost")
    if re.search(r"\bfeed\b", text):
        named.append("feed")
    # "find outlets" is a category search, not a request to ignore digesters.
    generic_outlet = "outlet" in text and not named
    if named and not generic_outlet:
        weights = {key: 0.06 for key in ACID_WHEY_OUTLET_WEIGHTS}
        weights["generator"] = 0.02
        for key in named:
            weights[key] = 0.25
        return weights
    if stream == "acid whey" or generic_outlet:
        return dict(ACID_WHEY_OUTLET_WEIGHTS)
    return {key: 0.12 for key in ACID_WHEY_OUTLET_WEIGHTS}


def _waste_fields(post_text: str) -> dict:
    lower = post_text.lower()
    if not _is_waste_ask(lower):
        return {}
    if "acid whey" in lower:
        stream = "acid whey"
    elif "whey" in lower:
        stream = "whey"
    elif "dairy" in lower or "by-product" in lower or "byproduct" in lower:
        stream = "dairy by-product"
    elif "compost" in lower:
        stream = "organics"
    else:
        stream = "organic waste"
    keywords = []
    for label, token in (
        ("acid whey", "acid-whey"),
        ("whey", "whey"),
        ("dairy", "dairy"),
        ("digester", "digester"),
        ("hauler", "hauler"),
        ("haul", "hauler"),
        ("compost", "compost"),
        ("feed", "feed"),
        ("outlet", "outlet"),
    ):
        if label in lower and token not in keywords:
            keywords.append(token)
    return {
        "mode": "waste_outlet",
        "need_type": "outlet",
        "stream": stream,
        "geography": _parse_states(post_text),
        "volume_gal_week": _parse_volume_gal_week(lower),
        "outlet_weights": _outlet_weights(lower, stream),
        "keywords": keywords,
    }


def outlet_key(contact: Contact) -> str:
    sub = (contact.sub_sector or "").lower()
    if "digester" in sub:
        return "digester"
    if "hauler" in sub:
        return "hauler"
    if "feed" in sub:
        return "feed"
    if "compost" in sub:
        return "compost"
    if contact.role == "outlet" and "dairy" in sub:
        return "whey_buyer"
    return "generator"


def _stream_fit(contact: Contact, stream: str | None) -> float:
    accepts = {item.lower() for item in contact.accepts}
    if not stream:
        return 0.0
    if stream == "acid whey" and "acid whey" in accepts:
        return STREAM_EXACT
    related = {"acid whey", "whey", "dairy by-product", "dairy"}
    if accepts & related and stream in {"acid whey", "whey", "dairy by-product"}:
        return STREAM_RELATED
    if stream == "organics" and any("compost" in item or "food" in item for item in accepts):
        return STREAM_RELATED
    return 0.0


def _geo_fit(contact: Contact, geography: list[str]) -> float:
    if not geography or not contact.state:
        return 0.0
    target = geography[0]
    if contact.state == target or contact.state in geography:
        return GEO_SAME
    if contact.state in NEIGHBORS.get(target, set()):
        return GEO_NEIGHBOR
    return 0.0


def _capacity_fit(contact: Contact, volume: int | None) -> float:
    if not volume or not contact.capacity_gal_week:
        return 0.0
    if contact.capacity_gal_week >= volume:
        return CAPACITY_FITS
    if contact.capacity_gal_week >= volume * 0.5:
        return CAPACITY_PARTIAL
    return 0.0


# ============================================================================
# AGENT TOOLS
# ============================================================================

def extract_need_from_post(post_text: str, author_name: str = "someone") -> str:
    """
    Extract what someone needs from their LinkedIn post or a broker ask.

    Args:
        post_text: The full text of the post or ask
        author_name: Name of the person who posted

    Returns:
        JSON with extracted need: author, need_type, keywords, context,
        and waste fields when the ask is about an outlet.
    """
    post_lower = post_text.lower()

    keywords = []
    need_type = "unknown"

    if "looking for" in post_lower or "need" in post_lower or "seeking" in post_lower or "find " in post_lower:
        if "packaging" in post_lower:
            keywords.append("packaging")
        if "bioplastic" in post_lower or "bio-plastic" in post_lower:
            keywords.append("bioplastics")
        if "sustainable" in post_lower or "sustainability" in post_lower:
            keywords.append("sustainability")
        if "material" in post_lower:
            keywords.append("materials")
        if "engineer" in post_lower:
            keywords.append("engineer")
        if "supplier" in post_lower or "vendor" in post_lower:
            keywords.append("supplier")
        if "investor" in post_lower or "funding" in post_lower:
            keywords.append("investment")
        if "partner" in post_lower:
            keywords.append("partnerships")
        if "advice" in post_lower or "help" in post_lower:
            keywords.append("advice")
        if "certification" in post_lower or "certified" in post_lower:
            keywords.append("certification")
        if "food" in post_lower:
            keywords.append("food-packaging")

        if "hire" in post_lower or "hiring" in post_lower:
            need_type = "hire"
        elif "invest" in post_lower or "funding" in post_lower:
            need_type = "investment"
        elif "partner" in post_lower:
            need_type = "partnership"
        elif "supplier" in post_lower or "vendor" in post_lower:
            need_type = "supplier"
        else:
            need_type = "advice/intro"

    waste = _waste_fields(post_text)
    if waste:
        need_type = waste.pop("need_type")
        for keyword in waste.pop("keywords"):
            if keyword not in keywords:
                keywords.append(keyword)

    result = {
        "author": author_name,
        "need_type": need_type,
        "keywords": keywords,
        "context": post_text[:200],
    }
    result.update(waste)
    return json.dumps(result)


def _score_waste_contact(contact: Contact, need: dict) -> dict:
    weights = need.get("outlet_weights") or ACID_WHEY_OUTLET_WEIGHTS
    key = outlet_key(contact)
    stream_fit = _stream_fit(contact, need.get("stream"))
    outlet_fit = float(weights.get(key, 0.0))
    geo_fit = _geo_fit(contact, need.get("geography") or [])
    # Capacity only counts when the fixture actually accepts the stream.
    # A compost yard's gallon number is not intake for acid whey.
    capacity_fit = _capacity_fit(contact, need.get("volume_gal_week")) if stream_fit > 0 else 0.0
    relationship = RELATIONSHIP_WEIGHT * contact.relationship_strength
    raw = stream_fit + outlet_fit + geo_fit + capacity_fit + relationship
    score = min(raw, 1.0)
    volume = need.get("volume_gal_week")
    bits = [
        f"{contact.sub_sector or contact.role or 'contact'} in {contact.city}, {contact.state}",
    ]
    if contact.accepts:
        bits.append("fixture accepts " + ", ".join(contact.accepts))
    else:
        bits.append("fixture does not list this stream as something they take")
    if capacity_fit > 0 and volume and contact.capacity_gal_week:
        bits.append(
            f"capacity {contact.capacity_gal_week:,} gal/week vs asked {volume:,}"
        )
    elif volume and contact.capacity_gal_week and stream_fit == 0:
        bits.append("listed capacity was not scored because the fixture does not accept this stream")
    elif contact.capacity_gal_week and stream_fit > 0:
        bits.append(f"capacity {contact.capacity_gal_week:,} gal/week")
    bits.append("Score is a fixture heuristic, not a chemistry or permit check")
    bits = [bit[:1].upper() + bit[1:] if bit else bit for bit in bits]
    why = ". ".join(bits) + "."
    return {
        "score": score,
        "why": why,
        "outlet_key": key,
        "breakdown": {
            "stream_fit": round(stream_fit, 4),
            "outlet_fit": round(outlet_fit, 4),
            "geo_fit": round(geo_fit, 4),
            "capacity_fit": round(capacity_fit, 4),
            "relationship": round(relationship, 4),
            "raw": round(raw, 4),
        },
    }


def find_matching_contacts(need_json: str, top_n: int = 3) -> str:
    """
    Find contacts from the fixture list who could help with the posted need.

    Waste-outlet asks use stream, outlet type, state, and capacity.
    Other asks keep the original tag overlap score.

    Args:
        need_json: JSON from extract_need_from_post
        top_n: Number of top matches to return

    Returns:
        JSON with matched contacts and match scores
    """
    need = json.loads(need_json)
    keywords = need.get("keywords", [])

    if need.get("mode") != "waste_outlet" and not keywords:
        return json.dumps({"matches": [], "message": "No clear need detected in post", "total_candidates": 0, "total_found": 0})

    matches = []
    if need.get("mode") == "waste_outlet":
        for contact in MY_CONTACTS:
            scored = _score_waste_contact(contact, need)
            ranked = RankedContact(
                contact=contact,
                rank_score=scored["score"],
                rank_justification=scored["why"],
                relevance_score=min(
                    1.0,
                    scored["breakdown"]["stream_fit"]
                    + scored["breakdown"]["outlet_fit"]
                    + scored["breakdown"]["geo_fit"]
                    + scored["breakdown"]["capacity_fit"],
                ),
                relationship_score=contact.relationship_strength,
            )
            row = ranked.model_dump(mode="json")
            row.update(
                {
                    "match_score": round(scored["score"], 2),
                    "relevance": round(row["relevance_score"], 2),
                    "matching_expertise": list(contact.accepts) or [contact.sub_sector or ""],
                    "why_good_match": scored["why"],
                    "score_breakdown": scored["breakdown"],
                    "outlet_key": scored["outlet_key"],
                }
            )
            matches.append(row)
        matches.sort(
            key=lambda item: (
                -item["score_breakdown"]["raw"],
                -(item["contact"].get("capacity_gal_week") or 0),
                item["contact"]["id"],
            )
        )
    else:
        for contact in MY_CONTACTS:
            relevance = 0
            matching_tags = []
            for keyword in keywords:
                for tag in contact.tags:
                    if keyword.lower() in tag.lower() or tag.lower() in keyword.lower():
                        relevance += 0.25
                        matching_tags.append(tag)
            relevance = min(relevance, 1.0)
            final_score = (0.7 * relevance) + (0.3 * contact.relationship_strength)
            if relevance > 0.2:
                matches.append(
                    {
                        "contact": contact.model_dump(mode="json"),
                        "match_score": round(final_score, 2),
                        "relevance": round(relevance, 2),
                        "matching_expertise": list(set(matching_tags)),
                        "why_good_match": (
                            f"{contact.name} has expertise in "
                            f"{', '.join(list(set(matching_tags))[:3])}"
                        ),
                    }
                )
        matches.sort(key=lambda item: item["match_score"], reverse=True)

    total_candidates = len(matches)
    matches = matches[:top_n]
    result = {
        "author_need": need.get("author", "someone") + " needs " + need.get("need_type", "help"),
        "keywords": keywords,
        "stream": need.get("stream"),
        "geography": need.get("geography") or [],
        "volume_gal_week": need.get("volume_gal_week"),
        "matches": matches,
        "total_candidates": total_candidates,
        "total_found": len(matches),
    }
    return json.dumps(result)


def _one_match(match_json: str) -> dict:
    match = json.loads(match_json)
    if isinstance(match, dict) and "matches" in match:
        if not match["matches"]:
            raise ValueError("No matches found to introduce")
        match = match["matches"][0]
    return match


def generate_intro_message(match_json: str, to_poster: bool = True) -> str:
    """
    Generate the original generic introduction message.

    This is the shipped drafter. It does not mention volume, state, or that
    the note must not be sent. The spike drafter is generate_outreach_draft.

    Args:
        match_json: JSON with a single match from find_matching_contacts
        to_poster: If True, message to person who posted. If False, message to your contact.

    Returns:
        Draft message text
    """
    match = _one_match(match_json)
    contact = match["contact"]
    expertise = match.get("matching_expertise", [])
    expertise = [item for item in expertise if item]

    if to_poster:
        message = "Hi! Saw your post and thought I could help connect you with someone perfect.\n\n"
        message += f"I'd like to introduce you to {contact['name']}, {contact['title']} at {contact['company']}. "
        message += (
            f"They have deep expertise in {', '.join(expertise[:2]) or 'this area'} "
            "which aligns directly with what you're looking for.\n\n"
        )
        message += f"Notes: {contact.get('notes', 'They are excellent in their field.')}\n\n"
        message += "Would you be open to a quick intro call? Happy to facilitate."
    else:
        message = f"Hi {contact['name'].split()[0]},\n\n"
        message += (
            f"I came across someone on LinkedIn who's looking for help with "
            f"{', '.join(expertise[:2]) or 'this'} - right up your alley!\n\n"
        )
        message += (
            "They seem like a great fit for your expertise. Would you be open to a quick intro? "
            "Happy to connect you if you have 15-20 mins to chat with them.\n\n"
        )
        message += "Let me know!"
    return message


def generate_outreach_draft(match_json: str, need_json: str) -> str:
    """
    Draft one email for a ranked outlet. Does not send it.

    Args:
        match_json: One match object from find_matching_contacts
        need_json: JSON from extract_need_from_post

    Returns:
        JSON with contact_id and a MessageDraft
    """
    match = _one_match(match_json)
    need = json.loads(need_json)
    contact = match["contact"]
    stream = need.get("stream") or "organic waste"
    volume = need.get("volume_gal_week")
    geography = need.get("geography") or []
    place = geography[0] if geography else (contact.get("state") or "the region")
    volume_phrase = f"{volume:,} gal/week of {stream}" if volume else f"an ongoing {stream} stream"
    key = match.get("outlet_key") or "outlet"
    if key == "hauler":
        ask_line = "haul this stream on a weekly basis"
    elif key == "generator":
        ask_line = "compare notes on where this stream can go"
    else:
        ask_line = "receive this stream"
    first = contact["name"].split()[0]
    kind = contact.get("sub_sector") or "contact"
    article = "an" if kind[:1].lower() in "aeiou" else "a"
    if volume:
        subject = f"{stream}: {volume:,} gal/week in {place}"
    else:
        subject = f"{stream} in {place}"
    body = (
        f"Hi {first},\n\n"
        f"Waste Network is brokering {volume_phrase} in {place}. "
        f"{contact['company']} in {contact.get('city')}, {contact.get('state')} is on our fixture list "
        f"as {article} {kind}.\n\n"
        f"{match.get('why_good_match', '')}\n\n"
        f"Would you have 20 minutes for a fit call about whether you can {ask_line}? "
        f"I have you at {contact.get('email')} and {contact.get('phone')}.\n\n"
        "DRAFT ONLY. This note was not sent.\n"
    )
    draft = MessageDraft(
        channel="email",
        subject=subject,
        body=body,
        tone="professional",
        char_count=len(body),
    )
    return json.dumps(
        {
            "contact_id": contact["id"],
            "name": contact["name"],
            "company": contact["company"],
            "draft": draft.model_dump(mode="json"),
        }
    )


def create_opportunity_summary(matches_json: str) -> str:
    """
    Create a summary of connector opportunities with action items.

    Args:
        matches_json: JSON from find_matching_contacts

    Returns:
        Human-readable summary
    """
    data = json.loads(matches_json)
    matches = data.get("matches", [])

    if not matches:
        return "No connector opportunities found. Keep monitoring for posts that match your network's expertise."

    summary = "**CONNECTOR OPPORTUNITY**\n\n"
    summary += f"Someone needs: {', '.join(data.get('keywords', []))}\n\n"
    summary += f"Found {len(matches)} contacts from your network who could help:\n\n"

    for i, match in enumerate(matches, 1):
        contact = match["contact"]
        summary += f"{i}. **{contact['name']}** ({contact['title']}) - Match: {match['match_score']}\n"
        summary += f"   Expertise: {', '.join(match['matching_expertise'])}\n"
        summary += f"   Why: {match['why_good_match']}\n\n"

    summary += "\n**NEXT ACTIONS:**\n"
    summary += f"1. Review the draft for {matches[0]['contact']['name']} (do not send it from this tool)\n"
    summary += "2. If a person decides to send it, log the reply, then use the follow-up dates\n"
    summary += "3. Track outcome on the pipeline board. Cards stay in drafted until a person acts.\n\n"
    summary += "**VALUE**: A reviewed draft is the whole product of this run. Nothing was emailed.\n"
    return summary


def _as_of_day(as_of: str) -> datetime:
    return datetime.strptime(as_of, "%Y-%m-%d")


def build_follow_up_schedule(matches_json: str, as_of: str = "2026-12-16") -> str:
    """
    Calendar for a person to follow up. Does not send anything.

    Args:
        matches_json: JSON with a matches list (usually the drafted subset)
        as_of: ISO date the schedule is counted from

    Returns:
        JSON schedule. Later stages are plans, not actions already taken.
    """
    data = json.loads(matches_json)
    start = _as_of_day(as_of)
    items = []
    for match in data.get("matches", []):
        contact = match["contact"]
        steps = []
        for offset, action, stage in (
            (0, "Review the draft. Do not send it from this tool.", "drafted"),
            (4, "If a person already sent the draft and there is no reply, write follow-up 1.", "follow_up_1"),
            (11, "If there is still no reply, write follow-up 2.", "follow_up_2"),
            (21, "Close the card or book a fit call.", "warm_intro"),
        ):
            steps.append(
                {
                    "date": (start + timedelta(days=offset)).date().isoformat(),
                    "action": action,
                    "planned_stage": stage,
                }
            )
        items.append(
            {
                "contact_id": contact["id"],
                "name": contact["name"],
                "company": contact["company"],
                "steps": steps,
            }
        )
    return json.dumps(
        {
            "policy": "drafts_only_never_send",
            "as_of": as_of,
            "day_count": "calendar days, not business days",
            "note": "The board stage stays drafted. Dates after day 0 are a reminder list for a person.",
            "items": items,
        }
    )


def build_pipeline_board(matches_json: str, drafts_json: str, as_of: str = "2026-12-16") -> str:
    """
    Build the pipeline board. No card is marked sent.

    Args:
        matches_json: JSON from find_matching_contacts
        drafts_json: JSON list from generate_outreach_draft
        as_of: ISO date stamped on the cards

    Returns:
        JSON board of PipelineCard objects
    """
    data = json.loads(matches_json)
    drafts = json.loads(drafts_json)
    drafts_by_id = {item["contact_id"]: item["draft"] for item in drafts}
    stamp = _as_of_day(as_of)
    cards = []
    for match in data.get("matches", []):
        contact = match["contact"]
        draft_payload = drafts_by_id.get(contact["id"])
        if draft_payload:
            stage = "drafted"
            draft_models = [MessageDraft(**draft_payload)]
        elif match["match_score"] >= 0.40:
            stage = "candidates"
            draft_models = []
        else:
            stage = "backlog"
            draft_models = []
        card = PipelineCard(
            id=f"card-{contact['id']}",
            need_spec_id=data.get("need_spec_id") or "need-offline",
            contact_id=contact["id"],
            stage=stage,
            rank_score=float(match["match_score"]),
            rank_justification=match.get("why_good_match") or match.get("rank_justification") or "",
            drafts=draft_models,
            next_action_date=stamp if stage == "drafted" else None,
            status_tags=["draft_only", "do_not_send"],
            created_at=stamp,
            updated_at=stamp,
        )
        row = card.model_dump(mode="json")
        row["name"] = contact["name"]
        row["company"] = contact["company"]
        row["location"] = contact.get("location")
        row["sub_sector"] = contact.get("sub_sector")
        cards.append(row)
    counts: dict[str, int] = {}
    for card in cards:
        counts[card["stage"]] = counts.get(card["stage"], 0) + 1
    return json.dumps(
        {
            "policy": "drafts_only_never_send",
            "as_of": as_of,
            "stage_counts": counts,
            "cards": cards,
        }
    )


def _maybe_build_live_agent():
    """Build the Vertex/ADK agent. Skipped entirely when NBH_OFFLINE=1."""
    if os.environ.get("NBH_OFFLINE") == "1":
        return None, None

    import google.auth
    from google.adk.agents import Agent
    from google.adk.apps.app import App

    _, project_id = google.auth.default()
    os.environ["GOOGLE_CLOUD_PROJECT"] = project_id
    os.environ["GOOGLE_CLOUD_LOCATION"] = "global"
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "True"

    live_agent = Agent(
        name="connector_agent",
        model="gemini-2.5-flash",
        instruction="""
        You are a Connector Agent that helps people facilitate valuable introductions
        and, for waste-outlet asks, a draft-only business development assistant.

        Your workflow:
        1. When you see a request, use extract_need_from_post
        2. Find matching contacts using find_matching_contacts
        3. Draft outreach with generate_outreach_draft. Also keep generate_intro_message for a short intro.
        4. Provide an opportunity summary with create_opportunity_summary
        5. Build a follow-up schedule with build_follow_up_schedule
        6. Build the pipeline board with build_pipeline_board

        Never send email, LinkedIn messages, or any other message.
        Leave every card in drafted, candidates, or backlog.
        Explain why each match scored the way it did.
        """,
        tools=[
            extract_need_from_post,
            find_matching_contacts,
            generate_intro_message,
            generate_outreach_draft,
            create_opportunity_summary,
            build_follow_up_schedule,
            build_pipeline_board,
        ],
    )
    live_app = App(root_agent=live_agent, name="network_bounty_hunter_agent")
    return live_agent, live_app


root_agent, app = _maybe_build_live_agent()
