"""Pydantic schemas for the shared database and all 4 agents."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

DealType = Literal["sale", "rent"]
AvailabilityStatus = Literal["available", "sold", "rented"]
WorkflowStatus = Literal[
    "draft",
    "seo_ready",
    "preview_ready",
    "pending_approval",
    "live",
    "removal_pending",
    "archived",
    "error",
]
ApprovalAction = Literal["publish", "update", "remove"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
LeadTier = Literal["hot", "warm", "cold"]


class PropertyInput(BaseModel):
    listing_code: str = Field(min_length=2)
    title: str = Field(min_length=3)
    deal_type: DealType
    area: str = Field(min_length=2)
    property_type: str = Field(min_length=2)
    bedrooms: int = Field(ge=0)
    size_sqft: int = Field(gt=0)
    price: float = Field(gt=0)
    currency: str = "BDT"
    availability_status: AvailabilityStatus = "available"
    description: str = ""
    legal_notes: Optional[str] = None

    @field_validator("legal_notes", mode="before")
    @classmethod
    def _empty_to_none(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s or None


class PropertyRecord(BaseModel):
    id: str
    listing_code: str
    slug: str
    title: str
    deal_type: DealType
    area: str
    property_type: str
    bedrooms: int
    size_sqft: int
    price: float
    currency: str
    availability_status: AvailabilityStatus
    workflow_status: WorkflowStatus = "draft"
    description: str = ""
    legal_notes: Optional[str] = None
    seo_json: dict[str, Any] = Field(default_factory=dict)
    branch_name: Optional[str] = None
    preview_url: Optional[str] = None
    live_url: Optional[str] = None
    last_error: Optional[str] = None
    created_at: str
    updated_at: str


class LeadRecord(BaseModel):
    id: str
    full_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    budget: Optional[float] = None
    preferred_location: Optional[str] = None
    timeline: Optional[str] = None
    score: int = 0
    tier: LeadTier = "cold"
    status: str = "new"
    handed_off: bool = False
    created_at: str
    updated_at: str


class ApprovalRecord(BaseModel):
    id: str
    property_id: str
    action_type: ApprovalAction
    branch_name: str
    preview_url: str
    checks_json: dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = "pending"
    reviewer_note: Optional[str] = None
    created_at: str
    decided_at: Optional[str] = None


class PerformanceRecord(BaseModel):
    id: str
    property_id: str
    week_start: str
    impressions: int
    clicks: int
    ctr: float
    inquiries: int
    bookings: int
    is_weak: bool = False
    seo_recommendation: Optional[str] = None
    created_at: str


class ViewingRecord(BaseModel):
    id: str
    property_id: str
    lead_id: str
    slot_start: str
    slot_end: str
    status: Literal["confirmed", "cancelled"] = "confirmed"
    created_at: str
