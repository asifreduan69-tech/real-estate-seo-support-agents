"""Agent 2: SEO Expert — local keyword research, grounded SEO copy/FAQs/JSON-LD, and weekly review."""

from __future__ import annotations

import json
from typing import Any, Optional

from app.db import SharedDB
from app.llm import LLMClient, load_prompt
from app.models import PerformanceRecord, PropertyRecord


def _local_keywords(prop: PropertyRecord) -> list[str]:
    deal_phrase = "for sale" if prop.deal_type == "sale" else "for rent"
    return [
        f"{prop.bedrooms} bedroom {prop.property_type} {deal_phrase} in {prop.area}",
        f"{prop.property_type} {deal_phrase} {prop.area}",
        f"{prop.area} real estate {deal_phrase}",
        f"{prop.size_sqft} sq ft {prop.property_type} {prop.area}",
    ]


def _build_json_ld(prop: PropertyRecord, faqs: list[dict[str, str]], base_url: str) -> dict[str, Any]:
    listing_url = f"{base_url.rstrip('/')}/listings/{prop.slug}"
    availability_uri = (
        "https://schema.org/InStock" if prop.availability_status == "available" else "https://schema.org/SoldOut"
    )
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "RealEstateListing",
                "name": prop.title,
                "url": listing_url,
                "description": prop.description or prop.title,
                "offers": {
                    "@type": "Offer",
                    "price": prop.price,
                    "priceCurrency": prop.currency,
                    "availability": availability_uri,
                },
                "floorSize": {
                    "@type": "QuantitativeValue",
                    "value": prop.size_sqft,
                    "unitCode": "FTK",
                },
                "numberOfRooms": prop.bedrooms,
                "address": {"@type": "PostalAddress", "addressLocality": prop.area},
            },
            {
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": f["question"],
                        "acceptedAnswer": {"@type": "Answer", "text": f["answer"]},
                    }
                    for f in faqs
                ],
            },
        ],
    }


class SEOExpertAgent:
    """Generates strictly DB-grounded SEO packages and runs weekly performance reviews."""

    def __init__(self, db: SharedDB, base_url: str = "http://127.0.0.1:8000", llm: Optional[LLMClient] = None) -> None:
        self.db = db
        self.base_url = base_url
        self.llm = llm

    def generate_seo_package(self, prop: PropertyRecord) -> PropertyRecord:
        deal_label = "for Sale" if prop.deal_type == "sale" else "for Rent"
        price_str = f"{prop.currency} {prop.price:,.0f}"
        keywords = _local_keywords(prop)

        # Deterministic strictly-grounded baseline (never invents facts)
        seo_title = f"{prop.bedrooms}-Bed {prop.property_type.title()} {deal_label} in {prop.area}"[:60]
        meta_desc = (
            f"{prop.title}: {prop.size_sqft:,} sq ft, {prop.bedrooms} bed, {price_str}. "
            f"Status: {prop.availability_status}. Book a viewing today."
        )[:155]
        listing_copy = (
            f"{prop.title} is a {prop.size_sqft:,} sq ft, {prop.bedrooms}-bedroom {prop.property_type} "
            f"{deal_label.lower()} in {prop.area}, listed at {price_str}. "
            f"{prop.description}"
        ).strip()
        faqs = [
            {
                "question": f"What is the price of {prop.title}?",
                "answer": f"The listed price is {price_str} ({prop.deal_type}).",
            },
            {
                "question": f"What is the size and layout of this {prop.property_type} in {prop.area}?",
                "answer": f"It measures {prop.size_sqft:,} sq ft with {prop.bedrooms} bedroom(s).",
            },
            {
                "question": "Is this property currently available?",
                "answer": f"Current verified availability status is: {prop.availability_status}.",
            },
        ]
        if prop.legal_notes:
            faqs.append(
                {
                    "question": "What legal documentation is on file?",
                    "answer": prop.legal_notes,
                }
            )

        if self.llm is not None and self.llm.is_configured:
            try:
                res = self.llm.complete_json(
                    load_prompt("seo_listing.md"),
                    json.dumps(prop.model_dump(exclude={"seo_json"}), ensure_ascii=False),
                )
                if res.get("seo_title"):
                    seo_title = str(res["seo_title"]).strip()[:60]
                if res.get("meta_description"):
                    meta_desc = str(res["meta_description"]).strip()[:155]
                if res.get("listing_copy"):
                    listing_copy = str(res["listing_copy"]).strip()
                if res.get("local_keywords"):
                    keywords = [str(k) for k in res["local_keywords"]][:8]
                if res.get("faqs"):
                    faqs = [
                        {"question": str(f["question"]), "answer": str(f["answer"])}
                        for f in res["faqs"]
                        if f.get("question") and f.get("answer")
                    ][:5]
            except Exception:
                pass

        seo_package = {
            "local_keywords": keywords,
            "seo_title": seo_title,
            "meta_description": meta_desc,
            "listing_copy": listing_copy,
            "faqs": faqs,
            "json_ld": _build_json_ld(prop, faqs, self.base_url),
        }
        return self.db.update_property(prop.id, seo_json=seo_package, workflow_status="seo_ready")

    def review_weekly_performance(
        self,
        week_start: str,
        metrics_by_property: list[dict[str, Any]],
    ) -> list[PerformanceRecord]:
        """Evaluate weekly impressions/CTR/inquiries and propose SEO improvements for weak pages."""
        results: list[PerformanceRecord] = []
        for m in metrics_by_property:
            prop = self.db.get_property(m["property_id"])
            if not prop:
                continue
            impressions = int(m.get("impressions", 0))
            clicks = int(m.get("clicks", 0))
            inquiries = int(m.get("inquiries", 0))
            bookings = int(m.get("bookings", 0))
            ctr = (clicks / impressions) * 100 if impressions > 0 else 0.0

            is_weak = (impressions >= 100 and ctr < 2.0) or (clicks >= 20 and inquiries == 0)
            rec_text: Optional[str] = None
            if is_weak:
                price_str = f"{prop.currency} {prop.price:,.0f}"
                rec_text = (
                    f"Weak page (CTR={ctr:.2f}%, inquiries={inquiries}): refresh SEO title to highlight "
                    f"'{prop.area} {prop.bedrooms}-Bed {prop.property_type} ({price_str})' and add clearer viewing CTA."
                )
            results.append(
                self.db.record_performance(
                    property_id=prop.id,
                    week_start=week_start,
                    impressions=impressions,
                    clicks=clicks,
                    inquiries=inquiries,
                    bookings=bookings,
                    is_weak=is_weak,
                    seo_recommendation=rec_text,
                )
            )
        return results
