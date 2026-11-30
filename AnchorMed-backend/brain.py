import os
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import List
from pydantic import BaseModel, Field
from google import genai
from dotenv import load_dotenv

# Always load .env from the same folder as brain.py
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
load_dotenv(dotenv_path=env_path)

GEMINI_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_KEY:
    raise RuntimeError("GEMINI_API_KEY is missing! Check your .env file and press Cmd + S.")

ai_client = genai.Client(api_key=GEMINI_KEY)

# Fast, high-capacity models unlocked on your key first
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]

# --- 1. PYDANTIC SCHEMAS ---

class SearchPlan(BaseModel):
    web_query: str = Field(description="Short clinical search term for trusted medical websites")
    scholar_query: str = Field(description="Academic search term for Google Scholar and Semantic Scholar")
    case_group: str = Field(description="Short snake_case category name, e.g. 'headache_issue' or 'eyelid_twitch'")
    matched_old_ids: List[int] = Field(description="IDs of active past logs belonging to this same issue, or empty list []")

class CommonCause(BaseModel):
    cause: str
    likelihood: str = Field(description="'Very Common', 'Common', or 'Less Common'")
    plain_english_explanation: str

class VerifiedSource(BaseModel):
    title: str
    source_type: str = Field(description="'Hospital Guideline' or 'Peer-Reviewed Study'")
    key_takeaway: str
    url: str

class CalmAssessmentReport(BaseModel):
    reassurance_headline: str = Field(description="Calm, grounded 1-sentence opening that reduces panic")
    pattern_insight: str = Field(description="How today's symptoms compare to past records")
    previous_log_new_status: str = Field(description="'Escalated', 'Improving', or 'Unchanged'")
    what_changed_note: str = Field(description="1-sentence note explaining how new symptoms or research updated previous conclusions")
    common_causes: List[CommonCause]
    verified_sources: List[VerifiedSource]
    red_flags: List[str] = Field(description="Clear, calm signs for when to visit a doctor")
    doctor_questions: List[str] = Field(description="3 helpful questions the user can ask a doctor")

# --- 2. TIMEOUT-PROTECTED GEMINI HELPER ---

def _single_gemini_call(model_name: str, prompt: str, schema: dict) -> str:
    response = ai_client.models.generate_content(
        model=model_name,
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_json_schema": schema,
        },
    )
    return response.text

def call_gemini_with_fallback(prompt: str, schema: dict, timeout_sec: int = 20) -> dict:
    """Tries each model with a hard 20s cutoff so SDK retries never hang."""
    last_error = None
    for model_name in FALLBACK_MODELS:
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            print(f"[AI] Requesting {model_name}...")
            future = executor.submit(_single_gemini_call, model_name, prompt, schema)
            raw_text = future.result(timeout=timeout_sec)
            print(f"[AI] {model_name} responded!")
            return json.loads(raw_text)
        except FuturesTimeoutError:
            print(f"[WARN] {model_name} timed out after {timeout_sec}s, switching model...")
            last_error = TimeoutError(f"{model_name} timed out")
        except Exception as e:
            print(f"[WARN] {model_name} failed ({type(e).__name__}: {e}), switching model...")
            last_error = e
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    raise last_error

# --- 3. AI FUNCTIONS ---

def generate_search_plan(symptoms: str, past_active_logs: list) -> dict:
    """Turns user symptoms into clean search terms and matches against active past logs."""
    prompt = f"""
    User's current symptoms: "{symptoms}"
    User's active past symptom logs: {json.dumps(past_active_logs)}

    1. Create short, accurate medical search queries for trusted websites and academic journals.
    2. Check if these symptoms continue or update any entry in 'active past symptom logs'.
       - If yes, reuse that log's exact 'case_group' and include its integer 'id' in 'matched_old_ids'.
       - If no, create a new short snake_case 'case_group' (e.g., 'headache_issue') and return [] for 'matched_old_ids'.
    """
    return call_gemini_with_fallback(prompt, SearchPlan.model_json_schema())

def build_calm_report(
    symptoms: str,
    severity: int,
    duration_days: int,
    past_active_logs: list,
    scraped_evidence: dict,
) -> dict:
    """Reads scraped medical pages + past history and generates the final anti-panic report."""
    prompt = f"""
    You are Achormed, a calm, evidence-based medical research assistant that protects users from health anxiety.

    CURRENT CHECK-IN:
    - Symptoms: "{symptoms}"
    - Severity: {severity}/10
    - Duration: {duration_days} days

    USER'S PAST ACTIVE RECORDS:
    {json.dumps(past_active_logs)}

    REAL MEDICAL DATA FETCHED VIA SCRAPINGDOG:
    {json.dumps(scraped_evidence)[:8000]}

    STRICT RULES:
    1. NEVER diagnose the user or use alarmist language.
    2. Order 'common_causes' strictly from MOST COMMON everyday reasons first to least common last.
    3. Use ONLY real URLs present inside 'REAL MEDICAL DATA FETCHED VIA SCRAPINGDOG'. Never invent links.
    4. In 'pattern_insight' and 'what_changed_note', explain how today's check-in or newly found studies update any previous logs.
    """
    return call_gemini_with_fallback(prompt, CalmAssessmentReport.model_json_schema())