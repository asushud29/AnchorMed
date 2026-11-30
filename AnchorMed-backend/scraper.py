import os
import json
import time
import hashlib
import sqlite3
import httpx
from dotenv import load_dotenv

# 1. Load your secret API keys from the .env file
load_dotenv()
SCRAPINGDOG_KEY = os.getenv("SCRAPINGDOG_API_KEY")
DB_NAME = "achormed.db"

# How long a saved Scrapingdog response stays valid before we fetch it again.
CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days

# Request keys that hold free text; we normalise them so "Eyelid  Twitching" and
# "eyelid twitching" share one cache entry.
_TEXT_KEYS = ("query", "search_query", "q")


def _init_cache(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS api_cache (fingerprint TEXT PRIMARY KEY, response_json TEXT)")
    try:
        conn.execute("ALTER TABLE api_cache ADD COLUMN created_at REAL")
    except sqlite3.OperationalError:
        pass  # column already exists


def get_cached_response(fingerprint: str):
    """Returns cached data only if it exists and is younger than the TTL."""
    conn = sqlite3.connect(DB_NAME)
    _init_cache(conn)
    row = conn.execute(
        "SELECT response_json, created_at FROM api_cache WHERE fingerprint=?", (fingerprint,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    created_at = row[1]
    # Old rows with no timestamp count as expired and get refreshed once
    if created_at is None or time.time() - created_at > CACHE_TTL_SECONDS:
        return None
    return json.loads(row[0])


def save_cached_response(fingerprint: str, data: dict):
    """Saves Scrapingdog's response with a timestamp so it can expire."""
    conn = sqlite3.connect(DB_NAME)
    _init_cache(conn)
    conn.execute(
        "INSERT OR REPLACE INTO api_cache (fingerprint, response_json, created_at) VALUES (?, ?, ?)",
        (fingerprint, json.dumps(data), time.time()),
    )
    conn.commit()
    conn.close()


async def call_scrapingdog(client: httpx.AsyncClient, endpoint: str, params: dict):
    """
    Sends a request to any Scrapingdog API (google, google_scholar, semantic_scholar/search,
    scrape, google_maps, brave/search, ...). Checks the local SQLite cache first so repeated
    requests cost 0 credits.
    """
    # Normalise free-text params so near-identical queries share one cache entry
    normalized = {
        k: (" ".join(v.lower().split()) if k in _TEXT_KEYS and isinstance(v, str) else v)
        for k, v in params.items()
    }
    raw_signature = f"{endpoint}:{json.dumps(normalized, sort_keys=True)}"
    fingerprint = hashlib.md5(raw_signature.encode()).hexdigest()

    cached_data = get_cached_response(fingerprint)
    if cached_data:
        print(f"[CACHE HIT] Reused saved data for /{endpoint} (0 credits used)")
        return cached_data

    request_params = {**params, "api_key": SCRAPINGDOG_KEY}
    url = f"https://api.scrapingdog.com/{endpoint}"

    print(f"[API CALL] Fetching live data from Scrapingdog /{endpoint}...")
    try:
        response = await client.get(url, params=request_params, timeout=45.0)
        if response.status_code == 200:
            # Some /scrape calls with markdown=true return plain text instead of JSON
            content_type = response.headers.get("content-type", "")
            data = response.json() if "application/json" in content_type else {"markdown": response.text}
            save_cached_response(fingerprint, data)
            return data
        else:
            print(f"[ERROR] Scrapingdog returned status {response.status_code}: {response.text}")
            return {"error": f"Status {response.status_code}"}
    except Exception as e:
        print(f"[EXCEPTION] Failed calling /{endpoint}: {e}")
        return {"error": str(e)}