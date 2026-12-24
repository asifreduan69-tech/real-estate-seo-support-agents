"""FastAPI web app tying all 4 agents together: Intake, Approval Dashboard, Preview/Live Pages, Chat & Viewings."""

from __future__ import annotations

from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from agents.code_expert import CodeManagementExpertAgent
from agents.orchestrator import OrchestratorAgent
from agents.seo_expert import SEOExpertAgent
from agents.support_expert import CustomerSupportExpertAgent
from app.config import PROJECT_ROOT, Settings, get_settings
from app.db import DoubleBookingError, SharedDB
from app.llm import LLMClient
from app.models import PropertyInput

templates = Jinja2Templates(directory=str(PROJECT_ROOT / "templates"))


class ChatPayload(BaseModel):
    message: str
    lead_id: Optional[str] = None
    full_name: Optional[str] = None
    phone: Optional[str] = None


class ViewingPayload(BaseModel):
    lead_id: str
    slot_start: str
    slot_end: str


def create_app(
    settings: Optional[Settings] = None,
    db: Optional[SharedDB] = None,
    llm: Optional[LLMClient] = None,
) -> FastAPI:
    cfg = settings or get_settings()
    shared_db = db or SharedDB(cfg.db_file)
    llm_client = llm if llm is not None else (LLMClient(cfg) if LLMClient(cfg).is_configured else None)

    orchestrator = OrchestratorAgent(shared_db)
    seo_agent = SEOExpertAgent(shared_db, base_url=cfg.app_base_url, llm=llm_client)
    code_agent = CodeManagementExpertAgent(
        shared_db, repo_dir=cfg.site_repo_path, base_url=cfg.app_base_url, agency_name=cfg.agency_name
    )
    support_agent = CustomerSupportExpertAgent(shared_db, llm=llm_client)

    app = FastAPI(title="Real Estate 4-Agent Workflow")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "summary": orchestrator.status_summary()}

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "properties": shared_db.list_properties(),
                "pending_approvals": shared_db.list_approvals(status="pending"),
            },
        )

    @app.post("/properties/add")
    def add_property(
        listing_code: str = Form(...),
        title: str = Form(...),
        deal_type: str = Form(...),
        area: str = Form(...),
        property_type: str = Form(...),
        bedrooms: int = Form(...),
        size_sqft: int = Form(...),
        price: float = Form(...),
        description: str = Form(default=""),
        legal_notes: Optional[str] = Form(default=None),
    ):
        payload = PropertyInput(
            listing_code=listing_code,
            title=title,
            deal_type=deal_type,  # type: ignore[arg-type]
            area=area,
            property_type=property_type,
            bedrooms=bedrooms,
            size_sqft=size_sqft,
            price=price,
            currency=cfg.default_currency,
            description=description,
            legal_notes=legal_notes,
        )
        prop, _ = orchestrator.intake_property(payload)
        orchestrator.dispatch_listing(
            prop.id,
            seo_handler=seo_agent.generate_seo_package,
            code_handler=lambda p: code_agent.build_preview_on_branch(p)[0],
        )
        return RedirectResponse(url="/", status_code=303)

    @app.post("/approvals/{approval_id}/decide")
    def decide(approval_id: str, decision: str = Form(...)):
        code_agent.apply_human_decision(approval_id, approved=(decision == "approve"))
        return RedirectResponse(url="/", status_code=303)

    @app.get("/preview/{slug}", response_class=HTMLResponse)
    def preview_listing(slug: str):
        path = cfg.site_repo_path / "previews" / f"{slug}.html"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Preview not found")
        return HTMLResponse(path.read_text(encoding="utf-8"), headers={"X-Robots-Tag": "noindex, nofollow"})

    @app.get("/listings/{slug}", response_class=HTMLResponse)
    def live_listing(slug: str):
        path = cfg.site_repo_path / "listings" / f"{slug}.html"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Listing is not published live yet")
        return HTMLResponse(path.read_text(encoding="utf-8"))

    @app.post("/api/chat/{slug}")
    def chat_endpoint(slug: str, body: ChatPayload):
        res = support_agent.handle_chat(
            property_slug=slug,
            message=body.message,
            lead_id=body.lead_id,
            full_name=body.full_name,
            phone=body.phone,
        )
        return JSONResponse(
            {
                "lead_id": res.lead_id,
                "reply": res.reply,
                "handed_off": res.handed_off,
                "handoff_reason": res.handoff_reason,
                "lead_score": res.lead_score,
                "lead_tier": res.lead_tier,
            }
        )

    @app.post("/api/viewings/{slug}/book")
    def book_viewing_endpoint(slug: str, body: ViewingPayload):
        try:
            v = support_agent.book_viewing_slot(slug, body.lead_id, body.slot_start, body.slot_end)
            return JSONResponse(v.model_dump())
        except DoubleBookingError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()
