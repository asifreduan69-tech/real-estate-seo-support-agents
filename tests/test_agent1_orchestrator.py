"""Phase 1 tests: Shared DB + Agent 1 (Orchestrator) tested on 3 sample properties."""

from __future__ import annotations

from pathlib import Path

import pytest

from agents.orchestrator import OrchestratorAgent
from app.config import PROJECT_ROOT
from app.db import SharedDB
from app.models import PropertyInput


@pytest.fixture()
def db(tmp_path: Path):
    database = SharedDB(tmp_path / "test_ops.db")
    yield database
    database.close()


def test_orchestrator_imports_3_sample_properties_and_preserves_nulls(db: SharedDB) -> None:
    orch = OrchestratorAgent(db)
    report = orch.import_properties_csv(PROJECT_ROOT / "data" / "sample_properties.csv")

    assert report.total_rows == 3
    assert report.created == 3
    assert report.rejected == 0
    assert len(db.list_properties()) == 3

    # PROP-002 has empty legal_notes in CSV -> must stay None (never invented)
    p2 = [p for p in db.list_properties() if p.listing_code == "PROP-002"][0]
    assert p2.legal_notes is None
    assert p2.deal_type == "rent"
    assert p2.workflow_status == "draft"

    # Re-importing same CSV updates idempotently without duplicating rows
    report2 = orch.import_properties_csv(PROJECT_ROOT / "data" / "sample_properties.csv")
    assert report2.created == 0 and report2.updated == 3
    assert len(db.list_properties()) == 3


def test_orchestrator_dispatches_tasks_tracks_status_and_reports_errors(db: SharedDB) -> None:
    orch = OrchestratorAgent(db)
    orch.import_properties_csv(PROJECT_ROOT / "data" / "sample_properties.csv")
    props = db.list_properties()

    # Successful dispatch through mocked SEO + Code handlers for first 2 properties
    for p in props[:2]:
        res = orch.dispatch_listing(
            p.id,
            seo_handler=lambda rec: rec,
            code_handler=lambda rec: rec,
        )
        assert res.ok is True
        assert res.workflow_status == "pending_approval"

    # Simulated failure on 3rd property -> Orchestrator catches, marks 'error', and reports cleanly
    def failing_code_step(rec):
        raise RuntimeError("Git branch creation failed")

    res_err = orch.dispatch_listing(props[2].id, seo_handler=lambda rec: rec, code_handler=failing_code_step)
    assert res_err.ok is False
    assert res_err.workflow_status == "error"
    assert "Git branch creation failed" in (res_err.error or "")

    summary = orch.status_summary()
    assert summary["total"] == 3
    assert summary["by_status"] == {"pending_approval": 2, "error": 1}
    assert len(summary["errors"]) == 1
    assert summary["errors"][0]["listing_code"] == props[2].listing_code


def test_orchestrator_form_intake_rejects_invalid_price() -> None:
    with pytest.raises(Exception):
        PropertyInput(
            listing_code="BAD-1",
            title="Invalid Price Flat",
            deal_type="sale",
            area="Gulshan",
            property_type="apartment",
            bedrooms=2,
            size_sqft=1200,
            price=-500,
        )
