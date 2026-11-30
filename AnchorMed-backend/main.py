import asyncio
import json
import sqlite3
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from scraper import call_scrapingdog
from database import init_db, get_active_logs, save_and_update_records, get_full_history
from brain import generate_search_plan, build_calm_report

app = FastAPI(title="AnchorMed API")
init_db()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

class SymptomCheckRequest(BaseModel):
    user_id: str = "demo_user"
    symptoms: str
    severity: int = 4
    duration_days: int = 1

def slim_papers(papers):
    """Keep only the useful fields so the 8000-char limit in brain.py isn't wasted."""
    return [
        {
            "title": p.get("title"),
            "year": p.get("year"),
            "venue": p.get("venue"),
            "citation_count": p.get("citation_count"),
            "tldr": p.get("tldr"),
            "abstract": (p.get("abstract") or "")[:400],
            "url": p.get("url"),
            "pdf_url": p.get("pdf_url"),
        }
        for p in papers
    ]

async def run_investigation_pipeline(req: SymptomCheckRequest):
    """Core pipeline shared by both the standard JSON endpoint and the live stream."""
    print(f"\n[STEP 1] Loading active logs for {req.user_id}...")
    past_logs = get_active_logs(req.user_id)

    print("[STEP 2] Generating clinical search plan via Gemini...")
    plan = await asyncio.to_thread(generate_search_plan, req.symptoms, past_logs)

    print(f"[STEP 3] Querying Scrapingdog APIs for '{plan['web_query']}'...")
    async with httpx.AsyncClient(timeout=6.0) as client:
        google_task = call_scrapingdog(client, "google", {
            "query": f"{plan['web_query']} (site:nih.gov OR site:mayoclinic.org OR site:nhs.uk OR site:clevelandclinic.org)"
        })
        scholar_task = call_scrapingdog(client, "google_scholar", {
            "query": plan["scholar_query"],
            "as_rr": "1",
            "as_ylo": "2019"
        })
        semantic_task = call_scrapingdog(client, "semantic_scholar/search", {
            "query": plan["scholar_query"],
            "publication_types": "Review",
            "year_min": "2019",
            "sort": "total-citations",
            "results": 5
        })

        results = await asyncio.gather(
            google_task, scholar_task, semantic_task, return_exceptions=True
        )
        google_data = results[0] if isinstance(results[0], dict) else {}
        scholar_data = results[1] if isinstance(results[1], dict) else {}
        semantic_data = results[2] if isinstance(results[2], dict) else {}

        top_urls = [
            item.get("link") for item in google_data.get("organic_results", [])[:2]
            if item.get("link")
        ]
        scraped_articles = []
        if top_urls:
            print(f"[STEP 4] Scraping top {len(top_urls)} hospital URLs (6s max)...")
            scrape_tasks = [
                call_scrapingdog(client, "scrape", {"url": u, "markdown": "true", "dynamic": "false"})
                for u in top_urls
            ]
            scrape_results = await asyncio.gather(*scrape_tasks, return_exceptions=True)
            scraped_articles = [r for r in scrape_results if isinstance(r, dict)]

    scraped_evidence = {
        "trusted_web_results": google_data.get("organic_results", [])[:4],
        "people_also_ask": google_data.get("related_questions", [])[:3],
        "google_scholar_reviews": scholar_data.get("scholar_results", [])[:4],
        "semantic_scholar_papers": slim_papers(semantic_data.get("results", [])[:4]),
        "full_guideline_excerpts": scraped_articles
    }

    print("[STEP 5] Synthesizing calm report via Gemini...")
    report = await asyncio.to_thread(
        build_calm_report,
        req.symptoms,
        req.severity,
        req.duration_days,
        past_logs,
        scraped_evidence
    )

    print("[STEP 6] Saving to SQLite database...")
    new_log_id = save_and_update_records(
        user_id=req.user_id,
        symptoms=req.symptoms,
        severity=req.severity,
        duration_days=req.duration_days,
        case_group=plan["case_group"],
        matched_old_ids=plan["matched_old_ids"],
        old_logs_new_status=report["previous_log_new_status"],
        updated_summary=report["reassurance_headline"] + " " + report["pattern_insight"],
        what_changed_note=report["what_changed_note"]
    )

    print("[DONE] Investigation complete!\n")
    return {"status": "complete", "new_log_id": new_log_id, "report": report}

# --- ENDPOINT 1: STANDARD JSON INVESTIGATION ---
@app.post("/api/investigate")
async def investigate_symptoms(req: SymptomCheckRequest):
    try:
        return await run_investigation_pipeline(req)
    except Exception as e:
        print(f"[ERROR] Investigation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- ENDPOINT 2: LIVE STREAMING INVESTIGATION ---
@app.post("/api/investigate/stream")
async def investigate_symptoms_stream(req: SymptomCheckRequest):
    async def event_stream():
        try:
            yield f"data: {json.dumps({'step': 'searching', 'message': 'Searching NIH, Mayo, NHS & Cleveland Clinic...'})}\n\n"
            result = await run_investigation_pipeline(req)
            yield f"data: {json.dumps({'step': 'complete', **result})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'step': 'error', 'message': str(e)})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")

# --- ENDPOINT 3: FETCH USER'S PAST DIARY & LIVING ASSESSMENTS ---
@app.get("/api/history/{user_id}")
def fetch_user_history(user_id: str):
    return get_full_history(user_id)

# --- ENDPOINT 4: MARK A PAST SYMPTOM AS RESOLVED / BETTER ---
@app.patch("/api/history/{log_id}")
def update_symptom_status(log_id: int, status: str):
    conn = sqlite3.connect("achormed.db")
    conn.execute("UPDATE symptom_logs SET status=? WHERE id=?", (status, log_id))
    conn.commit()
    conn.close()
    return {"updated": True, "log_id": log_id, "new_status": status}