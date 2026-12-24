"""Agent 1: Orchestrator — receives new properties (form or CSV/sheet), assigns tasks,
tracks each listing's workflow status, and reports errors cleanly.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from pydantic import ValidationError

from app.db import SharedDB
from app.models import PropertyInput, PropertyRecord


def make_property_slug(listing_code: str, title: str) -> str:
    raw = f"{listing_code}-{title}".lower()
    return re.sub(r"[^a-z0-9]+", "-", raw).strip("-")[:70]


@dataclass
class OrchestratorRunResult:
    property_id: str
    listing_code: str
    ok: bool
    workflow_status: str
    error: Optional[str] = None


@dataclass
class CSVImportReport:
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    rejected: int = 0
    errors: list[str] = field(default_factory=list)
    properties: list[PropertyRecord] = field(default_factory=list)


class OrchestratorAgent:
    """Central coordinator that owns property intake, task dispatch, status tracking, and error reporting."""

    def __init__(self, db: SharedDB) -> None:
        self.db = db

    def intake_property(self, payload: PropertyInput) -> tuple[PropertyRecord, bool]:
        """Validate and save a single property from a web form or API call."""
        data = payload.model_dump()
        data["slug"] = make_property_slug(payload.listing_code, payload.title)
        return self.db.upsert_property(data)

    def import_properties_csv(self, csv_path: Path) -> CSVImportReport:
        """Import properties from a CSV/Sheet export with per-row validation."""
        report = CSVImportReport()
        with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row_num, row in enumerate(reader, start=2):
                report.total_rows += 1
                try:
                    payload = PropertyInput(
                        listing_code=(row.get("listing_code") or "").strip(),
                        title=(row.get("title") or "").strip(),
                        deal_type=(row.get("deal_type") or "").strip().lower(),
                        area=(row.get("area") or "").strip(),
                        property_type=(row.get("property_type") or "").strip().lower(),
                        bedrooms=int(row["bedrooms"]),
                        size_sqft=int(row["size_sqft"]),
                        price=float(row["price"]),
                        currency=(row.get("currency") or "BDT").strip().upper(),
                        availability_status=(row.get("availability_status") or "available").strip().lower(),
                        description=(row.get("description") or "").strip(),
                        legal_notes=row.get("legal_notes"),
                    )
                    rec, created = self.intake_property(payload)
                    if created:
                        report.created += 1
                    else:
                        report.updated += 1
                    report.properties.append(rec)
                except (ValidationError, ValueError, KeyError) as exc:
                    report.rejected += 1
                    report.errors.append(f"Row {row_num}: {exc}")
        return report

    def dispatch_listing(
        self,
        property_id: str,
        seo_handler: Optional[Callable[[PropertyRecord], PropertyRecord]] = None,
        code_handler: Optional[Callable[[PropertyRecord], PropertyRecord]] = None,
    ) -> OrchestratorRunResult:
        """Assign SEO Expert -> Code Management Expert in sequence, tracking status and errors."""
        prop = self.db.get_property(property_id)
        if not prop:
            raise ValueError(f"Unknown property_id: {property_id}")

        try:
            if seo_handler is not None:
                prop = seo_handler(prop)
                prop = self.db.update_property(prop.id, workflow_status="seo_ready", last_error=None)

            if code_handler is not None:
                prop = code_handler(prop)
                prop = self.db.update_property(prop.id, workflow_status="pending_approval", last_error=None)

            return OrchestratorRunResult(
                property_id=prop.id,
                listing_code=prop.listing_code,
                ok=True,
                workflow_status=prop.workflow_status,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            self.db.update_property(prop.id, workflow_status="error", last_error=err_msg)
            return OrchestratorRunResult(
                property_id=prop.id,
                listing_code=prop.listing_code,
                ok=False,
                workflow_status="error",
                error=err_msg,
            )

    def status_summary(self) -> dict[str, object]:
        """Return counts by workflow status plus any listings currently in error."""
        props = self.db.list_properties()
        by_status: dict[str, int] = {}
        errors: list[dict[str, str]] = []
        for p in props:
            by_status[p.workflow_status] = by_status.get(p.workflow_status, 0) + 1
            if p.workflow_status == "error" and p.last_error:
                errors.append({"listing_code": p.listing_code, "error": p.last_error})
        return {"total": len(props), "by_status": by_status, "errors": errors}
