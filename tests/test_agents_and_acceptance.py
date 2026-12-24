"""Tests for Agents 2, 3, 4 on all 3 sample properties + all 3 required Acceptance Tests."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest
from fastapi.testclient import TestClient

from agents.code_expert import CodeManagementExpertAgent
from agents.orchestrator import OrchestratorAgent
from agents.seo_expert import SEOExpertAgent
from agents.support_expert import CustomerSupportExpertAgent
from app.config import PROJECT_ROOT, Settings
from app.db import DoubleBookingError, SharedDB
from app.web import create_app


@pytest.fixture()
def env(tmp_path: Path):
    cfg = Settings(
        _env_file=None,
        gemini_api_key="",
        db_path=str(tmp_path / "ops.db"),
        site_repo_dir=str(tmp_path / "site_repo"),
    )
    db = SharedDB(cfg.db_file)
    orch = OrchestratorAgent(db)
    orch.import_properties_csv(PROJECT_ROOT / "data" / "sample_properties.csv")
    yield cfg, db, orch
    db.close()


def test_agent2_seo_expert_on_3_sample_properties_and_weekly_review(env) -> None:
    cfg, db, _ = env
    seo = SEOExpertAgent(db, base_url=cfg.app_base_url, llm=None)

    props = db.list_properties()
    assert len(props) == 3

    for p in props:
        updated = seo.generate_seo_package(p)
        assert updated.workflow_status == "seo_ready"
        pkg = updated.seo_json
        assert len(pkg["seo_title"]) <= 60
        assert len(pkg["meta_description"]) <= 160
        assert len(pkg["local_keywords"]) >= 3
        assert pkg["json_ld"]["@context"] == "https://schema.org"
        # PROP-002 has legal_notes=None -> must NOT invent legal FAQs
        if p.listing_code == "PROP-002":
            assert all("legal" not in f["question"].lower() for f in pkg["faqs"])

    # Weekly review flags weak page (low CTR / 0 inquiries)
    perf = seo.review_weekly_performance(
        "2026-12-21",
        [
            {"property_id": props[0].id, "impressions": 500, "clicks": 3, "inquiries": 0, "bookings": 0},
            {"property_id": props[1].id, "impressions": 200, "clicks": 20, "inquiries": 5, "bookings": 2},
        ],
    )
    assert perf[0].is_weak is True and perf[0].seo_recommendation is not None
    assert perf[1].is_weak is False


def test_agent3_code_expert_branches_checks_approval_and_removal(env) -> None:
    cfg, db, orch = env
    seo = SEOExpertAgent(db, base_url=cfg.app_base_url, llm=None)
    code = CodeManagementExpertAgent(db, repo_dir=cfg.site_repo_path, base_url=cfg.app_base_url)

    props = db.list_properties()
    approvals = []
    for p in props:
        p_seo = seo.generate_seo_package(p)
        p_prev, appr = code.build_preview_on_branch(p_seo)
        assert p_prev.workflow_status == "pending_approval"
        assert appr.status == "pending"
        assert appr.checks_json["passed"] is True
        assert appr.checks_json["mobile_viewport"] is True
        assert appr.checks_json["json_ld_valid"] is True
        # Before human approval, listing MUST NOT exist on main branch!
        assert not (cfg.site_repo_path / "listings" / f"{p.slug}.html").exists()
        approvals.append(appr)

    # Approve PROP-001 -> merges branch to main & goes live
    live_p1 = code.apply_human_decision(approvals[0].id, approved=True, note="Looks great")
    assert live_p1.workflow_status == "live"
    assert (cfg.site_repo_path / "listings" / f"{live_p1.slug}.html").exists()

    # Mark PROP-001 sold -> prepares removal branch, still live until human approves removal!
    _, rem_appr = code.prepare_removal_on_branch(live_p1, new_availability="sold")
    assert rem_appr.action_type == "remove"
    assert (cfg.site_repo_path / "listings" / f"{live_p1.slug}.html").exists()

    archived = code.apply_human_decision(rem_appr.id, approved=True)
    assert archived.workflow_status == "archived"
    assert not (cfg.site_repo_path / "listings" / f"{live_p1.slug}.html").exists()


def test_agent4_support_grounding_handoff_and_double_booking_prevention(env) -> None:
    _, db, _ = env
    support = CustomerSupportExpertAgent(db, llm=None)
    props = db.list_properties()
    p1, p2 = props[0], props[1]  # p1 = Gulshan 38M sale; p2 = Banani 75k rent (no legal_notes)

    # Answers accurately from listing data
    r_price = support.handle_chat(p1.slug, "What is the price of this apartment?")
    assert "38,000,000" in r_price.reply and r_price.handed_off is False

    # Admits unknowns and hands off to human
    r_unk = support.handle_chat(p2.slug, "Does the building have a swimming pool on the roof?")
    assert "don't have that detail" in r_unk.reply.lower()
    assert r_unk.handed_off is True and r_unk.handoff_reason == "unknown"

    # Hands off negotiation, legal, and complaints
    assert support.handle_chat(p1.slug, "Can we negotiate a 15% discount?").handoff_reason == "negotiation"
    assert support.handle_chat(p1.slug, "Can you review the title deed legal terms?").handoff_reason == "legal"
    assert support.handle_chat(p1.slug, "I want to file a complaint, terrible service!").handoff_reason == "complaint"

    # Qualifies lead & books viewing without double-booking
    r_qual = support.handle_chat(
        p1.slug,
        "My budget is 40,000,000 in Gulshan and I want to buy within 1 month",
        full_name="Karim",
        phone="+8801711000111",
    )
    assert r_qual.lead_tier == "hot" and r_qual.lead_score >= 80

    v1 = support.book_viewing_slot(p1.slug, r_qual.lead_id, "2026-12-26T10:00:00+06:00", "2026-12-26T11:00:00+06:00")
    assert v1.status == "confirmed"

    # Second booking for same property + slot MUST raise DoubleBookingError
    lead2 = db.create_or_update_lead({"full_name": "Second Buyer"})
    with pytest.raises(DoubleBookingError):
        support.book_viewing_slot(p1.slug, lead2.id, "2026-12-26T10:00:00+06:00", "2026-12-26T11:00:00+06:00")


def test_acceptance_end_to_end_via_fastapi_dashboard(tmp_path: Path) -> None:
    """Covers all 3 Acceptance Criteria via the real FastAPI web app."""
    cfg = Settings(
        _env_file=None,
        gemini_api_key="",
        db_path=str(tmp_path / "accept.db"),
        site_repo_dir=str(tmp_path / "site_repo"),
    )
    db = SharedDB(cfg.db_file)
    app = create_app(settings=cfg, db=db, llm=None)
    client = TestClient(app)

    # Acceptance 1: New property produces a preview page waiting for approval (not live yet)
    r_add = client.post(
        "/properties/add",
        data={
            "listing_code": "PROP-101",
            "title": "3-Bed Park View Flat in Uttara",
            "deal_type": "sale",
            "area": "Uttara",
            "property_type": "apartment",
            "bedrooms": 3,
            "size_sqft": 1800,
            "price": 19500000,
            "description": "Sunny 3-bed flat near Uttara Park.",
        },
        follow_redirects=False,
    )
    assert r_add.status_code == 303
    prop = db.list_properties()[0]
    assert prop.workflow_status == "pending_approval"
    assert client.get(f"/preview/{prop.slug}").status_code == 200
    assert client.get(f"/listings/{prop.slug}").status_code == 404  # Not live before approval!

    # Human approves -> page goes live!
    appr = db.list_approvals(status="pending")[0]
    client.post(f"/approvals/{appr.id}/decide", data={"decision": "approve"})
    assert client.get(f"/listings/{prop.slug}").status_code == 200

    # Acceptance 2: Support answers correctly from listing data and admits unknowns
    c_ok = client.post(f"/api/chat/{prop.slug}", json={"message": "What is the price and size?"}).json()
    assert "19,500,000" in c_ok["reply"]
    c_unk = client.post(f"/api/chat/{prop.slug}", json={"message": "Does it include a private helipad?"}).json()
    assert c_unk["handed_off"] is True and "don't have that detail" in c_unk["reply"].lower()

    # Acceptance 3: Qualified lead saved and viewing booked without double booking
    c_qual = client.post(
        f"/api/chat/{prop.slug}",
        json={"message": "Budget 20,000,000 in Uttara within 1 month", "full_name": "Nadia", "phone": "+8801711223344"},
    ).json()
    assert c_qual["lead_tier"] == "hot"

    b1 = client.post(
        f"/api/viewings/{prop.slug}/book",
        json={"lead_id": c_qual["lead_id"], "slot_start": "2026-12-27T15:00:00+06:00", "slot_end": "2026-12-27T16:00:00+06:00"},
    )
    assert b1.status_code == 200

    # Duplicate slot returns HTTP 409 Conflict
    b2 = client.post(
        f"/api/viewings/{prop.slug}/book",
        json={"lead_id": c_qual["lead_id"], "slot_start": "2026-12-27T15:00:00+06:00", "slot_end": "2026-12-27T16:00:00+06:00"},
    )
    assert b2.status_code == 409
    db.close()
