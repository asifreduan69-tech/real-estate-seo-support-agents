# Real Estate 4-Agent Workflow (SEO Pages, Code Branches, Support & Viewings)

An agentic workflow turning each new real estate listing into an SEO-optimized web page on a separate Git branch, gating publishing/removal on human approval, answering website inquiries strictly from verified listing data, qualifying leads, booking double-booking-proof viewings, and running weekly SEO performance reviews.

## Agents
1. **Orchestrator (`agents/orchestrator.py`):** Receives properties (web form or CSV/Sheet), dispatches SEO → Code tasks, tracks workflow status, and reports errors.
2. **SEO Expert (`agents/seo_expert.py`):** Researches local keywords and writes grounded title, meta description, listing copy, FAQs, and `schema.org` JSON-LD (`RealEstateListing` + `FAQPage`), plus weekly weak-page reviews.
3. **Code Management Expert (`agents/code_expert.py`):** Builds listing pages on separate Git branches (`listing/<slug>`), verifies mobile viewport, speed, broken links, alt text, and JSON-LD, generates preview pages (`/preview/<slug>`), merges to `main` ONLY on human approval, and prepares removal branches (`remove/<slug>`) when sold/rented.
4. **Customer Support Expert (`agents/support_expert.py`):** Powers the embedded listing chat strictly from verified DB data, hands off price negotiation, legal questions, complaints, and unknowns to a human agent, qualifies leads (budget/location/timeline), and books viewings with a DB unique slot constraint (zero double-booking).

## Quick Start
```powershell
# Run all tests (including all 3 Acceptance Tests)
.\.venv\Scripts\python.exe -m pytest -v

# Start the Operations Dashboard & Live Listing Site
.\.venv\Scripts\uvicorn.exe app.web:app --host 127.0.0.1 --port 8001
```
