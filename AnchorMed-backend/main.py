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

# ---------------------------------------------------------------------------
# SETTINGS: change these to match where your users are
# ---------------------------------------------------------------------------
MAPS_DOMAIN = "google.co.in"      # Google domain used for the Maps search
MAPS_COUNTRY = "in"               # two-letter country code for the Maps search

# Only these place types are allowed, so nobody can spend your credits on arbitrary queries
CARE_KINDS = {"urgent care clinic", "emergency room hospital", "general physician clinic", "pharmacy"}

# Fallback search engines may only return links from these sites
TRUSTED_DOMAINS = ("nih.gov", "mayoclinic.org", "nhs.uk", "clevelandclinic.org")


class SymptomCheckRequest(BaseModel):
    user_id: str = "demo_user"
    symptoms: str
    severity: int = 4
    duration_days: int = 1


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------
def _only_trusted(items):
    return [i for i in items if any(d in (i.get("link") or "") for d in TRUSTED_DOMAINS)]


async def search_with_fallback(client, query: str) -> dict:
    """Google -> Brave -> Bing (5 credits each). Stops at the first one with usable results."""
    data = await call_scrapingdog(client, "google", {"query": query})
    if isinstance(data, dict) and data.get("organic_results"):
        return data

    print("[FALLBACK] Google returned nothing, trying Brave...")
    brave = await call_scrapingdog(client, "brave/search", {"query": query})
    items = _only_trusted(brave.get("organic_results", [])) if isinstance(brave, dict) else []
    if items:
        return {"organic_results": items}

    print("[FALLBACK] Brave returned nothing usable, trying Bing...")
    bing = await call_scrapingdog(client, "bing/search", {"query": query, "cc": "us"})
    raw = bing.get("bing_data", []) if isinstance(bing, dict) else []
    # TEMP: uncomment once to confirm Bing's field names, then delete
    # print(raw[:1])
    items = _only_trusted([
        {
            "title": i.get("title"),
            "link": i.get("link") or i.get("url"),
            "snippet": i.get("snippet") or i.get("description"),
        }
        for i in raw
    ])
    return {"organic_results": items}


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


async def _scrapingdog_json(endpoint: str, params: dict) -> dict:
    """One-off Scrapingdog call for the on-demand endpoints. Raises 502 if it fails."""
    async with httpx.AsyncClient() as client:
        data = await call_scrapingdog(client, endpoint, params)
    if not isinstance(data, dict) or "error" in data:
        detail = data.get("error", "Upstream error") if isinstance(data, dict) else "Upstream error"
        raise HTTPException(status_code=502, detail=detail)
    return data


# ---------------------------------------------------------------------------
# CORE PIPELINE
# ---------------------------------------------------------------------------
async def run_investigation_pipeline(req: SymptomCheckRequest, progress=None):
    """Core pipeline shared by both the standard JSON endpoint and the live stream."""
    async def emit(step: str, message: str):
        if progress:
            await progress(step, message)

    await emit("reading", "Reading your check-in and past logs")
    print(f"\n[STEP 1] Loading active logs for {req.user_id}...")
    past_logs = get_active_logs(req.user_id)

    print("[STEP 2] Generating clinical search plan via Gemini...")
    plan = await asyncio.to_thread(generate_search_plan, req.symptoms, past_logs)

    await emit("searching", "Searching trusted medical sites")
    print(f"[STEP 3] Querying Scrapingdog APIs for '{plan['web_query']}'...")
    async with httpx.AsyncClient(timeout=6.0) as client:
        google_task = search_with_fallback(
            client,
            f"{plan['web_query']} (site:nih.gov OR site:mayoclinic.org OR site:nhs.uk OR site:clevelandclinic.org)",
        )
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
        await emit("studies", "Reading guideline pages and studies")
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
    print(f"[DEBUG] semantic papers: {len(scraped_evidence['semantic_scholar_papers'])}, "
          f"people_also_ask: {len(scraped_evidence['people_also_ask'])}")

    await emit("writing", "Writing your calm summary")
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
    return {
        "status": "complete",
        "new_log_id": new_log_id,
        "report": report,
        "search_term": plan["web_query"],
    }


# --- ENDPOINT 1: STANDARD JSON INVESTIGATION ---
@app.post("/api/investigate")
async def investigate_symptoms(req: SymptomCheckRequest):
    try:
        return await run_investigation_pipeline(req)
    except Exception as e:
        print(f"[ERROR] Investigation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# --- ENDPOINT 2: LIVE STREAMING INVESTIGATION (real progress steps) ---
@app.post("/api/investigate/stream")
async def investigate_symptoms_stream(req: SymptomCheckRequest):
    queue: asyncio.Queue = asyncio.Queue()

    async def progress(step, message):
        await queue.put({"step": step, "message": message})

    async def worker():
        try:
            result = await run_investigation_pipeline(req, progress)
            await queue.put({"step": "complete", **result})
        except Exception as e:
            print(f"[ERROR] Investigation failed: {e}")
            await queue.put({"step": "error", "message": str(e)})
        finally:
            await queue.put(None)

    async def event_stream():
        task = asyncio.create_task(worker())
        while True:
            item = await queue.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"
        await task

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


# ---------------------------------------------------------------------------
# ON-DEMAND ENDPOINTS: each one runs only when the user taps a button,
# so no credits are spent on every check-in. All are cached (7 days).
# ---------------------------------------------------------------------------

# --- ENDPOINT 5: CARE NEARBY (Google Maps Search, 5 credits) ---
@app.get("/api/care-nearby")
async def care_nearby(lat: float, lng: float, kind: str = "urgent care clinic"):
    if kind not in CARE_KINDS:
        raise HTTPException(status_code=400, detail="Unknown place type")
    # Round to ~1 km: better cache hits and a less precise location sent onward
    lat, lng = round(lat, 2), round(lng, 2)
    data = await _scrapingdog_json("google_maps", {
        "query": kind,
        "ll": f"@{lat},{lng},14z",
        "domain": MAPS_DOMAIN,
        "country": MAPS_COUNTRY,
    })
    places = []
    for p in data.get("search_results", [])[:5]:
        gps = p.get("gps_coordinates") or {}
        places.append({
            "title": p.get("title"),
            "type": p.get("type"),
            "rating": p.get("rating"),
            "reviews": p.get("reviews"),
            "address": p.get("address"),
            "open_state": p.get("open_state"),
            "phone": p.get("phone"),
            "place_id": p.get("place_id"),
            "lat": gps.get("latitude"),
            "lng": gps.get("longitude"),
        })
    return {"places": places}


# --- ENDPOINT 6: SHORT EXPLAINER VIDEOS (YouTube Search, 5 credits) ---
@app.get("/api/videos")
async def explainer_videos(q: str):
    q = " ".join(q.split())[:120]
    if not q:
        raise HTTPException(status_code=400, detail="Missing query")
    async with httpx.AsyncClient() as client:
        # Scrapingdog's sample uses "search_query"; if that returns nothing, retry with "query"
        data = await call_scrapingdog(client, "youtube/search", {"search_query": q})
        if not data.get("video_results"):
            data = await call_scrapingdog(client, "youtube/search", {"query": q})
    raw = data.get("video_results") or []
    if not raw and "error" in data:
        raise HTTPException(status_code=502, detail=data["error"])
    # TEMP: uncomment once to confirm YouTube's field names, then delete
    # print(raw[:1])
    videos = []
    for v in raw[:4]:
        thumb = v.get("thumbnail")
        if isinstance(thumb, dict):
            thumb = thumb.get("static") or thumb.get("url")
        ch = v.get("channel")
        videos.append({
            "title": v.get("title"),
            "url": v.get("link") or v.get("url"),
            "thumbnail": thumb,
            "channel": (ch.get("name") if isinstance(ch, dict) else ch) or "",
        })
    return {"videos": [v for v in videos if v["url"]]}


# --- ENDPOINT 7: SEARCH INTEREST OVER TIME (Google Trends, 5 credits) ---
@app.get("/api/interest")
async def symptom_interest(q: str):
    q = " ".join(q.lower().split())[:60]
    if not q:
        raise HTTPException(status_code=400, detail="Missing query")
    data = await _scrapingdog_json("google_trends", {
        "query": q,
        "data_type": "TIMESERIES",
        # worldwide by default; add "geo": "IN" to limit to one country
    })
    points = []
    for row in (data.get("interest_over_time") or {}).get("timeline_data", []):
        vals = row.get("values") or []
        if not vals:
            continue
        try:
            val = int(vals[0].get("extracted_value", vals[0].get("value", 0)))
        except (TypeError, ValueError):
            val = 0
        points.append({"date": row.get("date"), "value": val})
    return {"points": points}


# --- ENDPOINT 8: COMMUNITY DISCUSSIONS, Reddit/Quora links only (Google Search, 5 credits) ---
@app.get("/api/community")
async def community_threads(q: str):
    q = " ".join(q.split())[:100]
    if not q:
        raise HTTPException(status_code=400, detail="Missing query")
    data = await _scrapingdog_json("google", {"query": f"{q} (site:reddit.com OR site:quora.com)"})
    threads = [
        {
            "title": r.get("title"),
            "url": r.get("link"),
            "snippet": r.get("snippet"),
            "site": "Reddit" if "reddit.com" in (r.get("link") or "") else "Quora",
        }
        for r in data.get("organic_results", [])
        if any(d in (r.get("link") or "") for d in ("reddit.com", "quora.com"))
    ][:5]
    return {"threads": threads}


# --- ENDPOINT 9: GOOGLE AI MODE (10 credits; off by default in the frontend) ---
@app.get("/api/ai-mode")
async def google_ai_mode(q: str):
    q = " ".join(q.split())[:120]
    if not q:
        raise HTTPException(status_code=400, detail="Missing query")
    data = await _scrapingdog_json("google/ai_mode", {"query": q})
    # TEMP: uncomment once to confirm field names, then delete
    # print(list(data.keys())); print(data.get("text_blocks", [])[:3])
    lines = []
    for b in data.get("text_blocks", []):
        if b.get("type") == "list":
            for it in b.get("items", []):
                t = it if isinstance(it, str) else (it.get("text") or it.get("snippet") or "")
                if t:
                    lines.append("• " + t)
        else:
            t = b.get("text") or b.get("snippet")
            if t:
                lines.append(t)
    refs = [{"title": r.get("title"), "url": r.get("link")}
            for r in data.get("references", [])[:5] if r.get("link")]
    return {"text": lines[:12], "references": refs}