"""Agent 4: Customer Support Expert — DB-grounded website chat, handoff guardrails,
lead qualification & scoring, and double-booking-proof viewing scheduler.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

from app.db import DoubleBookingError, SharedDB
from app.llm import LLMClient, load_prompt, wrap_untrusted
from app.models import LeadRecord, PropertyRecord, ViewingRecord

HANDOFF_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("negotiation", re.compile(r"\b(discount|negotiate|lower the price|counter[\s-]?offer|cheaper|reduce price)\b", re.IGNORECASE)),
    ("legal", re.compile(r"\b(legal|lawyer|title deed|ownership deed|rajuk|mortgage|bank loan|contract clause|tax)\b", re.IGNORECASE)),
    ("complaint", re.compile(r"\b(complaint|complain|terrible|scam|worst|rude|angry|furious|disappointed)\b", re.IGNORECASE)),
]


@dataclass
class SupportReply:
    lead_id: str
    reply: str
    handed_off: bool
    handoff_reason: Optional[str] = None
    lead_score: int = 0
    lead_tier: str = "cold"


def _score_lead(budget: Optional[float], location: Optional[str], timeline: Optional[str], prop_price: float) -> tuple[int, str]:
    score = 10
    if budget is not None and budget >= prop_price * 0.8:
        score += 35
    elif budget is not None:
        score += 15
    if location:
        score += 20
    t_low = (timeline or "").lower()
    if any(w in t_low for w in ("immediate", "asap", "this month", "1 month", "next week", "2 weeks")):
        score += 35
    elif any(w in t_low for w in ("2 month", "3 month", "4 month", "6 month", "quarter")):
        score += 20
    score = min(100, score)
    tier = "hot" if score >= 70 else ("warm" if score >= 45 else "cold")
    return score, tier


def _extract_qualification(msg: str) -> dict[str, Optional[object]]:
    low = msg.lower()
    out: dict[str, Optional[object]] = {"budget": None, "preferred_location": None, "timeline": None}

    crore = re.search(r"(\d+(?:\.\d+)?)\s*crore", low)
    lakh = re.search(r"(\d+(?:\.\d+)?)\s*lakh", low)
    num = re.search(r"(?:budget|price|up to|around|bdt|tk)\s*(?:is|of|:|-)?\s*(\d{1,3}(?:,\d{3})+|\d{4,9})", low)
    if crore:
        out["budget"] = float(crore.group(1)) * 10_000_000
    elif lakh:
        out["budget"] = float(lakh.group(1)) * 100_000
    elif num:
        out["budget"] = float(num.group(1).replace(",", ""))

    for area in ("Gulshan", "Banani", "Dhanmondi", "Uttara", "Bashundhara", "Mirpur", "Baridhara"):
        if area.lower() in low:
            out["preferred_location"] = area
            break

    tm = re.search(r"(within\s*1\s*month|next\s*week|2\s*weeks|immediately|asap|[2-6]\s*months?|next\s*quarter|browsing)", low)
    if tm:
        out["timeline"] = tm.group(1)
    return out


class CustomerSupportExpertAgent:
    """Answers listing inquiries strictly from verified DB data, qualifies leads, and books viewings."""

    def __init__(self, db: SharedDB, llm: Optional[LLMClient] = None) -> None:
        self.db = db
        self.llm = llm

    def handle_chat(
        self,
        property_slug: str,
        message: str,
        lead_id: Optional[str] = None,
        full_name: Optional[str] = None,
        phone: Optional[str] = None,
    ) -> SupportReply:
        prop = self.db.get_property_by_slug(property_slug)
        if not prop:
            raise ValueError(f"Listing not found: {property_slug}")

        lead = self.db.create_or_update_lead(
            {"full_name": full_name, "phone": phone},
            lead_id=lead_id,
        )
        self.db.add_conversation(lead.id, prop.id, "visitor", message)

        if lead.handed_off:
            return SupportReply(
                lead_id=lead.id,
                reply="Your inquiry has been handed off to our human real estate agent, who will respond shortly.",
                handed_off=True,
                handoff_reason="already_handed_off",
                lead_score=lead.score,
                lead_tier=lead.tier,
            )

        # 1. Hard guardrail handoff check (negotiation, legal, complaint)
        for reason, pat in HANDOFF_RULES:
            if pat.search(message):
                # If asking about legal_notes specifically and legal_notes IS missing, still hand off!
                reply = (
                    f"I'm passing your {reason} question directly to our human real estate agent "
                    "so they can assist you accurately."
                )
                lead = self.db.create_or_update_lead({"handed_off": True, "status": "handed_off"}, lead_id=lead.id)
                self.db.add_conversation(lead.id, prop.id, "bot", reply, handoff_reason=reason)
                return SupportReply(lead.id, reply, True, reason, lead.score, lead.tier)

        # 2. Extract qualification signals & update lead score
        extracted = _extract_qualification(message)
        budget = extracted["budget"] if extracted["budget"] is not None else lead.budget
        loc = extracted["preferred_location"] or lead.preferred_location
        timeline = extracted["timeline"] or lead.timeline
        score, tier = _score_lead(budget, loc, timeline, prop.price)
        new_status = "qualified" if (budget and loc and timeline) else lead.status
        lead = self.db.create_or_update_lead(
            {
                "budget": budget,
                "preferred_location": loc,
                "timeline": timeline,
                "score": score,
                "tier": tier,
                "status": new_status,
            },
            lead_id=lead.id,
        )

        # 3. Grounded Q&A strictly from verified PropertyRecord
        low = message.lower()
        price_str = f"{prop.currency} {prop.price:,.0f}"
        reply: Optional[str] = None
        handed_off = False
        handoff_reason: Optional[str] = None

        if any(w in low for w in ("price", "cost", "how much", "rent")):
            reply = f"The verified listed price for {prop.title} is {price_str} ({prop.deal_type})."
        elif any(w in low for w in ("size", "sq ft", "sqft", "square", "bedroom", "bed")):
            reply = f"{prop.title} is {prop.size_sqft:,} sq ft with {prop.bedrooms} bedroom(s) in {prop.area}."
        elif any(w in low for w in ("available", "sold", "rented", "status")):
            reply = f"Current verified status for {prop.title}: {prop.availability_status}."
        elif any(w in low for w in ("parking", "garden", "balcony", "furnished", "generator", "security", "detail", "feature")):
            if prop.description:
                reply = f"Listed details for {prop.title}: {prop.description}"
        elif any(w in low for w in ("budget", "month", "week", "asap", "gulshan", "banani", "dhanmondi")) and "?" not in low:
            # Pure qualification reply — ask next missing qualification question
            if not budget:
                reply = "Thanks! What is your approximate budget?"
            elif not loc:
                reply = "Got it! Which preferred location/area are you considering?"
            elif not timeline:
                reply = "Great! What is your target move-in or purchase timeline?"
            else:
                reply = (
                    f"Thank you! I've saved your preferences (budget: {budget:,.0f}, area: {loc}, timeline: {timeline}). "
                    "Would you like to book a viewing slot below?"
                )

        if reply is None and self.llm is not None and self.llm.is_configured:
            try:
                res = self.llm.complete_json(
                    load_prompt("support_chat.md"),
                    json.dumps(
                        {
                            "property": prop.model_dump(exclude={"seo_json"}),
                            "message": wrap_untrusted("untrusted_customer_message", message),
                        },
                        ensure_ascii=False,
                    ),
                )
                reply = str(res.get("reply") or "")
                handed_off = bool(res.get("needs_handoff"))
                handoff_reason = res.get("handoff_reason")
            except Exception:
                reply = None

        # Unknown question -> admit honestly and hand off to human agent
        if not reply:
            reply = (
                f"I don't have that detail on file for {prop.title}. "
                "I'm passing your question to our human real estate agent so they can confirm it for you."
            )
            handed_off = True
            handoff_reason = "unknown"

        if handed_off:
            lead = self.db.create_or_update_lead({"handed_off": True, "status": "handed_off"}, lead_id=lead.id)

        self.db.add_conversation(lead.id, prop.id, "bot", reply, handoff_reason=handoff_reason)
        return SupportReply(lead.id, reply, handed_off, handoff_reason, lead.score, lead.tier)

    def book_viewing_slot(
        self,
        property_slug: str,
        lead_id: str,
        slot_start: str,
        slot_end: str,
    ) -> ViewingRecord:
        """Confirm a viewing slot, refusing sold/rented listings and preventing double-booking."""
        prop = self.db.get_property_by_slug(property_slug)
        if not prop:
            raise ValueError(f"Listing not found: {property_slug}")
        if prop.availability_status != "available":
            raise ValueError(f"Cannot book viewing: property is marked {prop.availability_status}.")
        viewing = self.db.book_viewing(prop.id, lead_id, slot_start, slot_end)
        self.db.create_or_update_lead({"status": "viewing_booked"}, lead_id=lead_id)
        return viewing
