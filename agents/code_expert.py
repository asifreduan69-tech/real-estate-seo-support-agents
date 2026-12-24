"""Agent 3: Code Management Expert — builds/updates/removes listing pages on separate Git branches,
checks mobile layout, speed, broken links & JSON-LD, and publishes ONLY after human approval.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

from app.config import PROJECT_ROOT
from app.db import SharedDB
from app.models import ApprovalRecord, PropertyRecord


def _git(repo_dir: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def run_page_quality_checks(html: str) -> dict[str, Any]:
    """Deterministic checks for mobile viewport, page weight/speed, broken links, alt text, and JSON-LD."""
    soup = BeautifulSoup(html, "lxml")
    has_viewport = soup.find("meta", attrs={"name": "viewport"}) is not None
    size_kb = round(len(html.encode("utf-8")) / 1024, 2)
    speed_ok = size_kb <= 150.0

    broken_links = [
        a.get("href")
        for a in soup.find_all("a", href=True)
        if not (a.get("href") or "").strip() or (a.get("href") or "").strip() in ("#", "javascript:void(0)")
    ]
    imgs = soup.find_all("img")
    missing_alt = sum(1 for img in imgs if not (img.get("alt") or "").strip())

    ld_script = soup.find("script", attrs={"type": "application/ld+json"})
    json_ld_valid = False
    if ld_script and ld_script.string:
        try:
            json.loads(ld_script.string)
            json_ld_valid = True
        except json.JSONDecodeError:
            json_ld_valid = False

    passed = has_viewport and speed_ok and not broken_links and missing_alt == 0 and json_ld_valid
    return {
        "passed": passed,
        "mobile_viewport": has_viewport,
        "size_kb": size_kb,
        "speed_ok": speed_ok,
        "broken_links": broken_links,
        "missing_alt_count": missing_alt,
        "json_ld_valid": json_ld_valid,
    }


class CodeManagementExpertAgent:
    """Manages listing HTML pages on dedicated Git branches and enforces human approval before publish/removal."""

    def __init__(self, db: SharedDB, repo_dir: Path, base_url: str = "http://127.0.0.1:8000", agency_name: str = "Prime Dhaka Realty") -> None:
        self.db = db
        self.repo_dir = Path(repo_dir)
        self.base_url = base_url.rstrip("/")
        self.agency_name = agency_name
        self._jinja = Environment(loader=FileSystemLoader(str(PROJECT_ROOT / "templates")), autoescape=True)
        self._ensure_repo()

    def _ensure_repo(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        (self.repo_dir / "listings").mkdir(exist_ok=True)
        (self.repo_dir / "previews").mkdir(exist_ok=True)
        if not (self.repo_dir / ".git").exists():
            _git(self.repo_dir, "init", "-b", "main")
            _git(self.repo_dir, "config", "user.name", "Code Management Expert")
            _git(self.repo_dir, "config", "user.email", "code-expert@local.test")
            (self.repo_dir / "index.html").write_text("<html><body><h1>Listings</h1></body></html>", encoding="utf-8")
            _git(self.repo_dir, "add", "index.html")
            _git(self.repo_dir, "commit", "-m", "Initialize listing site repo")

    def render_listing_html(self, prop: PropertyRecord, is_preview: bool = False) -> str:
        tpl = self._jinja.get_template("listing_page.html")
        seo = prop.seo_json or {}
        json_ld_str = json.dumps(seo.get("json_ld") or {}, ensure_ascii=False, indent=2)
        return tpl.render(
            prop=prop,
            seo=seo,
            json_ld_str=json_ld_str,
            agency_name=self.agency_name,
            is_preview=is_preview,
        )

    def build_preview_on_branch(self, prop: PropertyRecord) -> tuple[PropertyRecord, ApprovalRecord]:
        """Generate HTML on a separate `listing/<slug>` branch, run QA checks, and queue human approval."""
        branch = f"listing/{prop.slug}"
        html_live = self.render_listing_html(prop, is_preview=False)
        html_preview = self.render_listing_html(prop, is_preview=True)
        checks = run_page_quality_checks(html_live)

        # Save preview copy outside main so reviewers can inspect before merge
        (self.repo_dir / "previews" / f"{prop.slug}.html").write_text(html_preview, encoding="utf-8")

        # Commit listing page ONLY on the separate feature branch (NOT main!)
        _git(self.repo_dir, "checkout", "main")
        _git(self.repo_dir, "checkout", "-B", branch)
        listing_file = self.repo_dir / "listings" / f"{prop.slug}.html"
        listing_file.parent.mkdir(parents=True, exist_ok=True)
        listing_file.write_text(html_live, encoding="utf-8")
        _git(self.repo_dir, "add", f"listings/{prop.slug}.html")
        _git(self.repo_dir, "commit", "--allow-empty", "-m", f"Prepare listing page for {prop.listing_code}")
        _git(self.repo_dir, "checkout", "main")

        preview_url = f"{self.base_url}/preview/{prop.slug}"
        updated = self.db.update_property(
            prop.id,
            branch_name=branch,
            preview_url=preview_url,
            workflow_status="pending_approval",
        )
        approval = self.db.create_approval(
            property_id=prop.id,
            action_type="publish",
            branch_name=branch,
            preview_url=preview_url,
            checks_json=checks,
        )
        return updated, approval

    def prepare_removal_on_branch(self, prop: PropertyRecord, new_availability: str = "sold") -> tuple[PropertyRecord, ApprovalRecord]:
        """Prepare a sold/rented listing removal on a separate branch; waits for human approval."""
        branch = f"remove/{prop.slug}"
        self.db.update_property(prop.id, availability_status=new_availability, workflow_status="removal_pending")

        _git(self.repo_dir, "checkout", "main")
        _git(self.repo_dir, "checkout", "-B", branch)
        listing_file = self.repo_dir / "listings" / f"{prop.slug}.html"
        if listing_file.exists():
            _git(self.repo_dir, "rm", "-f", f"listings/{prop.slug}.html")
        _git(self.repo_dir, "commit", "--allow-empty", "-m", f"Remove {new_availability} listing {prop.listing_code}")
        _git(self.repo_dir, "checkout", "main")

        approval = self.db.create_approval(
            property_id=prop.id,
            action_type="remove",
            branch_name=branch,
            preview_url=prop.live_url or f"{self.base_url}/listings/{prop.slug}",
            checks_json={"reason": f"Listing marked {new_availability}", "passed": True},
        )
        return self.db.get_property(prop.id), approval

    def apply_human_decision(self, approval_id: str, approved: bool, note: str = "") -> PropertyRecord:
        """Merge branch to main ONLY when human approves; otherwise leave main untouched."""
        approvals = [a for a in self.db.list_approvals() if a.id == approval_id]
        if not approvals:
            raise ValueError(f"Approval not found: {approval_id}")
        appr = approvals[0]
        prop = self.db.get_property(appr.property_id)
        if not prop:
            raise ValueError("Property not found")

        if not approved:
            self.db.decide_approval(approval_id, "rejected", note=note)
            return self.db.update_property(prop.id, workflow_status="draft")

        _git(self.repo_dir, "checkout", "main")
        _git(self.repo_dir, "merge", "--no-ff", appr.branch_name, "-m", f"Approved {appr.action_type}: {prop.listing_code}")
        self.db.decide_approval(approval_id, "approved", note=note)

        if appr.action_type == "remove":
            return self.db.update_property(prop.id, workflow_status="archived", live_url=None)
        live_url = f"{self.base_url}/listings/{prop.slug}"
        return self.db.update_property(prop.id, workflow_status="live", live_url=live_url)
