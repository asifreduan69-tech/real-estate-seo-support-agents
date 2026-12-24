"""Shared SQLite database repository for all 4 agents (6 tables, WAL mode, unique viewing slots)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.models import (
    ApprovalRecord,
    LeadRecord,
    PerformanceRecord,
    PropertyRecord,
    ViewingRecord,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DoubleBookingError(ValueError):
    """Raised when attempting to confirm an already-booked viewing slot."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
    id                  TEXT PRIMARY KEY,
    listing_code        TEXT NOT NULL UNIQUE,
    slug                TEXT NOT NULL UNIQUE,
    title               TEXT NOT NULL,
    deal_type           TEXT NOT NULL,
    area                TEXT NOT NULL,
    property_type       TEXT NOT NULL,
    bedrooms            INTEGER NOT NULL,
    size_sqft           INTEGER NOT NULL,
    price               REAL NOT NULL,
    currency            TEXT NOT NULL DEFAULT 'BDT',
    availability_status TEXT NOT NULL DEFAULT 'available',
    workflow_status     TEXT NOT NULL DEFAULT 'draft',
    description         TEXT NOT NULL DEFAULT '',
    legal_notes         TEXT,
    seo_json            TEXT NOT NULL DEFAULT '{}',
    branch_name         TEXT,
    preview_url         TEXT,
    live_url            TEXT,
    last_error          TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leads (
    id                 TEXT PRIMARY KEY,
    full_name          TEXT,
    phone              TEXT,
    email              TEXT,
    budget             REAL,
    preferred_location TEXT,
    timeline           TEXT,
    score              INTEGER NOT NULL DEFAULT 0,
    tier               TEXT NOT NULL DEFAULT 'cold',
    status             TEXT NOT NULL DEFAULT 'new',
    handed_off         INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id             TEXT PRIMARY KEY,
    lead_id        TEXT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    property_id    TEXT REFERENCES properties(id) ON DELETE SET NULL,
    role           TEXT NOT NULL,
    message        TEXT NOT NULL,
    handoff_reason TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id            TEXT PRIMARY KEY,
    property_id   TEXT NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    action_type   TEXT NOT NULL,
    branch_name   TEXT NOT NULL,
    preview_url   TEXT NOT NULL,
    checks_json   TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'pending',
    reviewer_note TEXT,
    created_at    TEXT NOT NULL,
    decided_at    TEXT
);

CREATE TABLE IF NOT EXISTS page_performance (
    id                 TEXT PRIMARY KEY,
    property_id        TEXT NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    week_start         TEXT NOT NULL,
    impressions        INTEGER NOT NULL DEFAULT 0,
    clicks             INTEGER NOT NULL DEFAULT 0,
    ctr                REAL NOT NULL DEFAULT 0.0,
    inquiries          INTEGER NOT NULL DEFAULT 0,
    bookings           INTEGER NOT NULL DEFAULT 0,
    is_weak            INTEGER NOT NULL DEFAULT 0,
    seo_recommendation TEXT,
    created_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS viewings (
    id          TEXT PRIMARY KEY,
    property_id TEXT NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    lead_id     TEXT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    slot_start  TEXT NOT NULL,
    slot_end    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'confirmed',
    created_at  TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_viewings_confirmed_slot
    ON viewings (property_id, slot_start)
    WHERE status = 'confirmed';
"""


class SharedDB:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------ properties ------------------------------
    @staticmethod
    def _row_to_prop(row: sqlite3.Row) -> PropertyRecord:
        return PropertyRecord(
            id=row["id"],
            listing_code=row["listing_code"],
            slug=row["slug"],
            title=row["title"],
            deal_type=row["deal_type"],
            area=row["area"],
            property_type=row["property_type"],
            bedrooms=row["bedrooms"],
            size_sqft=row["size_sqft"],
            price=float(row["price"]),
            currency=row["currency"],
            availability_status=row["availability_status"],
            workflow_status=row["workflow_status"],
            description=row["description"],
            legal_notes=row["legal_notes"],
            seo_json=json.loads(row["seo_json"] or "{}"),
            branch_name=row["branch_name"],
            preview_url=row["preview_url"],
            live_url=row["live_url"],
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_property(self, data: dict[str, Any]) -> tuple[PropertyRecord, bool]:
        """Insert or update property by listing_code. Returns (record, created)."""
        now = utc_now()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM properties WHERE listing_code = ?", (data["listing_code"],)
            ).fetchone()
            if existing:
                pid = existing["id"]
                self._conn.execute(
                    """
                    UPDATE properties
                    SET title=?, deal_type=?, area=?, property_type=?, bedrooms=?, size_sqft=?,
                        price=?, currency=?, availability_status=?, description=?, legal_notes=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        data["title"], data["deal_type"], data["area"], data["property_type"],
                        int(data["bedrooms"]), int(data["size_sqft"]), float(data["price"]),
                        data.get("currency", "BDT"), data.get("availability_status", "available"),
                        data.get("description", ""), data.get("legal_notes"), now, pid,
                    ),
                )
                created = False
            else:
                pid = str(uuid.uuid4())
                self._conn.execute(
                    """
                    INSERT INTO properties (
                        id, listing_code, slug, title, deal_type, area, property_type,
                        bedrooms, size_sqft, price, currency, availability_status,
                        workflow_status, description, legal_notes, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)
                    """,
                    (
                        pid, data["listing_code"], data["slug"], data["title"], data["deal_type"],
                        data["area"], data["property_type"], int(data["bedrooms"]), int(data["size_sqft"]),
                        float(data["price"]), data.get("currency", "BDT"),
                        data.get("availability_status", "available"), data.get("description", ""),
                        data.get("legal_notes"), now, now,
                    ),
                )
                created = True
            self._conn.commit()
        rec = self.get_property(pid)
        assert rec is not None
        return rec, created

    def get_property(self, property_id: str) -> Optional[PropertyRecord]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
        return self._row_to_prop(row) if row else None

    def get_property_by_slug(self, slug: str) -> Optional[PropertyRecord]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM properties WHERE slug = ?", (slug,)).fetchone()
        return self._row_to_prop(row) if row else None

    def list_properties(self, workflow_status: Optional[str] = None) -> list[PropertyRecord]:
        with self._lock:
            if workflow_status:
                rows = self._conn.execute(
                    "SELECT * FROM properties WHERE workflow_status = ? ORDER BY listing_code",
                    (workflow_status,),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM properties ORDER BY listing_code").fetchall()
        return [self._row_to_prop(r) for r in rows]

    def update_property(self, property_id: str, **updates: Any) -> PropertyRecord:
        allowed = {
            "availability_status", "workflow_status", "seo_json",
            "branch_name", "preview_url", "live_url", "last_error",
        }
        cols: list[str] = []
        vals: list[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "seo_json":
                v = json.dumps(v, ensure_ascii=False)
            cols.append(f"{k} = ?")
            vals.append(v)
        cols.append("updated_at = ?")
        vals.append(utc_now())
        vals.append(property_id)
        with self._lock:
            self._conn.execute(f"UPDATE properties SET {', '.join(cols)} WHERE id = ?", vals)
            self._conn.commit()
        rec = self.get_property(property_id)
        assert rec is not None
        return rec

    # ------------------------------ approvals -------------------------------
    def create_approval(
        self,
        property_id: str,
        action_type: str,
        branch_name: str,
        preview_url: str,
        checks_json: dict[str, Any],
    ) -> ApprovalRecord:
        aid = str(uuid.uuid4())
        now = utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approvals (id, property_id, action_type, branch_name, preview_url, checks_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (aid, property_id, action_type, branch_name, preview_url, json.dumps(checks_json), now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM approvals WHERE id = ?", (aid,)).fetchone()
        return ApprovalRecord(
            id=row["id"], property_id=row["property_id"], action_type=row["action_type"],
            branch_name=row["branch_name"], preview_url=row["preview_url"],
            checks_json=json.loads(row["checks_json"] or "{}"), status=row["status"],
            reviewer_note=row["reviewer_note"], created_at=row["created_at"], decided_at=row["decided_at"],
        )

    def decide_approval(self, approval_id: str, status: str, note: Optional[str] = None) -> ApprovalRecord:
        now = utc_now()
        with self._lock:
            self._conn.execute(
                "UPDATE approvals SET status=?, reviewer_note=?, decided_at=? WHERE id=?",
                (status, note, now, approval_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return ApprovalRecord(
            id=row["id"], property_id=row["property_id"], action_type=row["action_type"],
            branch_name=row["branch_name"], preview_url=row["preview_url"],
            checks_json=json.loads(row["checks_json"] or "{}"), status=row["status"],
            reviewer_note=row["reviewer_note"], created_at=row["created_at"], decided_at=row["decided_at"],
        )

    def list_approvals(self, status: Optional[str] = None) -> list[ApprovalRecord]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM approvals ORDER BY created_at DESC").fetchall()
        return [
            ApprovalRecord(
                id=r["id"], property_id=r["property_id"], action_type=r["action_type"],
                branch_name=r["branch_name"], preview_url=r["preview_url"],
                checks_json=json.loads(r["checks_json"] or "{}"), status=r["status"],
                reviewer_note=r["reviewer_note"], created_at=r["created_at"], decided_at=r["decided_at"],
            )
            for r in rows
        ]

    # ------------------------- leads & conversations ------------------------
    def create_or_update_lead(self, data: dict[str, Any], lead_id: Optional[str] = None) -> LeadRecord:
        now = utc_now()
        with self._lock:
            if lead_id:
                existing = self._conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            else:
                existing = None
            if existing:
                lid = existing["id"]
                merged = dict(existing)
                for k in ("full_name", "phone", "email", "budget", "preferred_location", "timeline", "score", "tier", "status", "handed_off"):
                    if k in data and data[k] is not None:
                        merged[k] = data[k]
                self._conn.execute(
                    """
                    UPDATE leads
                    SET full_name=?, phone=?, email=?, budget=?, preferred_location=?, timeline=?,
                        score=?, tier=?, status=?, handed_off=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        merged["full_name"], merged["phone"], merged["email"], merged["budget"],
                        merged["preferred_location"], merged["timeline"], int(merged["score"]),
                        merged["tier"], merged["status"], int(bool(merged["handed_off"])), now, lid,
                    ),
                )
            else:
                lid = lead_id or str(uuid.uuid4())
                self._conn.execute(
                    """
                    INSERT INTO leads (
                        id, full_name, phone, email, budget, preferred_location, timeline,
                        score, tier, status, handed_off, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lid, data.get("full_name"), data.get("phone"), data.get("email"),
                        data.get("budget"), data.get("preferred_location"), data.get("timeline"),
                        int(data.get("score", 0)), data.get("tier", "cold"), data.get("status", "new"),
                        int(bool(data.get("handed_off", False))), now, now,
                    ),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
        return LeadRecord(
            id=row["id"], full_name=row["full_name"], phone=row["phone"], email=row["email"],
            budget=row["budget"], preferred_location=row["preferred_location"], timeline=row["timeline"],
            score=row["score"], tier=row["tier"], status=row["status"],
            handed_off=bool(row["handed_off"]), created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def add_conversation(
        self, lead_id: str, property_id: Optional[str], role: str, message: str, handoff_reason: Optional[str] = None
    ) -> str:
        cid = str(uuid.uuid4())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conversations (id, lead_id, property_id, role, message, handoff_reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, lead_id, property_id, role, message, handoff_reason, utc_now()),
            )
            self._conn.commit()
        return cid

    def list_conversations(self, lead_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM conversations WHERE lead_id = ? ORDER BY created_at ASC", (lead_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------- viewings & performance -----------------------
    def book_viewing(self, property_id: str, lead_id: str, slot_start: str, slot_end: str) -> ViewingRecord:
        vid = str(uuid.uuid4())
        now = utc_now()
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO viewings (id, property_id, lead_id, slot_start, slot_end, status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'confirmed', ?)
                    """,
                    (vid, property_id, lead_id, slot_start, slot_end, now),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise DoubleBookingError(f"Slot {slot_start} is already booked for this property.") from exc
            row = self._conn.execute("SELECT * FROM viewings WHERE id = ?", (vid,)).fetchone()
        return ViewingRecord(**dict(row))

    def list_viewings(self, property_id: Optional[str] = None) -> list[ViewingRecord]:
        with self._lock:
            if property_id:
                rows = self._conn.execute(
                    "SELECT * FROM viewings WHERE property_id = ? ORDER BY slot_start", (property_id,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM viewings ORDER BY slot_start").fetchall()
        return [ViewingRecord(**dict(r)) for r in rows]

    def record_performance(
        self,
        property_id: str,
        week_start: str,
        impressions: int,
        clicks: int,
        inquiries: int,
        bookings: int,
        is_weak: bool = False,
        seo_recommendation: Optional[str] = None,
    ) -> PerformanceRecord:
        pid = str(uuid.uuid4())
        ctr = round((clicks / impressions) * 100, 2) if impressions > 0 else 0.0
        now = utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO page_performance (
                    id, property_id, week_start, impressions, clicks, ctr,
                    inquiries, bookings, is_weak, seo_recommendation, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, property_id, week_start, impressions, clicks, ctr, inquiries, bookings, int(is_weak), seo_recommendation, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM page_performance WHERE id = ?", (pid,)).fetchone()
        return PerformanceRecord(
            id=row["id"], property_id=row["property_id"], week_start=row["week_start"],
            impressions=row["impressions"], clicks=row["clicks"], ctr=row["ctr"],
            inquiries=row["inquiries"], bookings=row["bookings"], is_weak=bool(row["is_weak"]),
            seo_recommendation=row["seo_recommendation"], created_at=row["created_at"],
        )
