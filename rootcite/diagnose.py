"""Gemini calls: the RootCite diagnosis, the plain baseline, and the postmortem."""
import json
import random
import time
from typing import Literal, Optional

from pydantic import BaseModel, Field

from . import config
from .collector import render_pack

CauseType = Literal["crash", "bad_config", "resource_exhaustion", "latency", "dependency_failure", "unknown"]


class Claim(BaseModel):
    text: str = Field(description="One factual statement about the incident")
    evidence_ids: list[str] = Field(description="IDs from the evidence pack that support this statement")


class Cause(BaseModel):
    service: str = Field(description="Deployment name of the service that failed first")
    cause_type: CauseType
    status: Literal["confirmed", "hypothesis"]
    confidence: float = Field(ge=0, le=1)
    summary: str = Field(description="One sentence explanation")
    claims: list[Claim]


class Action(BaseModel):
    description: str
    command: str = Field(description="A single kubectl command, without the namespace flag")
    risk: Literal["low", "medium", "high"]


class Diagnosis(BaseModel):
    causes: list[Cause] = Field(description="Up to 3 candidate root causes, most likely first")
    symptoms: list[Claim] = Field(description="Effects seen in other services, each with evidence IDs")
    proposed_action: Optional[Action] = None
    missing_data: list[str] = Field(default_factory=list)
    not_enough_evidence: bool = False


class BaselineAnswer(BaseModel):
    service: str
    cause_type: CauseType
    explanation: str


SYSTEM_PROMPT = """You are an incident investigator helping an on-call engineer. You receive an ALERT and an EVIDENCE PACK from a Kubernetes cluster running a microservices shop. Every evidence item has an ID in square brackets.

Rules:
1. Use only the evidence pack. Do not invent facts about this system.
2. Every claim must cite one or more evidence IDs exactly as written, e.g. L-checkoutservice-003. A claim with no ID is not allowed.
3. Rank up to 3 candidate root causes, most likely first. For each give the deployment name of the faulty service, the cause type, status (confirmed only if the evidence directly shows it, otherwise hypothesis) and confidence from 0 to 1.
4. Separate symptoms (errors in callers) from the cause (the service that failed first). A service whose pod is missing, crash-looping, OOMKilled, misconfigured or slow is a stronger cause than one that only reports errors calling others.
5. Compare config values across services: a service address with an unusual port is a likely bad_config.
6. If the evidence is not enough, set not_enough_evidence to true, list what data is missing, and do not guess.
7. Suggest at most one safe next action as a single kubectl command (rollout undo, scale to 1, or set resources) on exactly one deployment written as deployment/<name>, with flags in --flag=value form (e.g. kubectl scale deployment/cartservice --replicas=1). Never suggest deleting namespaces, deployments or data.
Reply only in the JSON schema provided."""

BASELINE_PROMPT = "Here are the recent logs from a microservices application that is having an incident. What is the root cause? Name the service and the cause type.\n\n"

POSTMORTEM_PROMPT = """Write a blameless incident postmortem in Markdown from the CONFIRMED DIAGNOSIS, the ENGINEER REVIEW and the EVIDENCE PACK below. Sections: Summary, Impact, Timeline, Root cause, Resolution, What went well, Follow-up actions. Every factual sentence must end with the evidence IDs that support it in square brackets. If something is unknown, write "Unknown" instead of guessing. Keep it under 400 words."""


class GeminiUnavailable(RuntimeError):
    pass


def _client():
    if not config.GEMINI_API_KEY:
        raise GeminiUnavailable("GEMINI_API_KEY is not set. Put it in the .env file.")
    from google import genai
    from google.genai import types
    return genai.Client(api_key=config.GEMINI_API_KEY,
                        http_options=types.HttpOptions(timeout=config.GEMINI_TIMEOUT_S * 1000))


def _cost(model: str, tin: int, tout: int) -> float:
    p = config.PRICES.get(model, {"input": 0, "output": 0})
    return round(tin / 1e6 * p["input"] + tout / 1e6 * p["output"], 6)


def call_gemini(model: str, contents: str, system: str | None = None, schema=None) -> dict:
    """One Gemini call with bounded retries on 429/5xx. Returns text, parsed object and usage."""
    from google.genai import errors, types
    client = _client()
    cfg = {"temperature": 0, "thinking_config": types.ThinkingConfig(thinking_level=config.THINKING_LEVEL)}
    if system:
        cfg["system_instruction"] = system
    if schema is not None:
        cfg["response_mime_type"] = "application/json"
        cfg["response_schema"] = schema
    last_err = None
    t0 = time.time()
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            resp = client.models.generate_content(
                model=model, contents=contents, config=types.GenerateContentConfig(**cfg))
            um = resp.usage_metadata
            tin = getattr(um, "prompt_token_count", 0) or 0
            # thinking tokens are billed as output, so count them in the cost
            tout = (getattr(um, "candidates_token_count", 0) or 0) + (getattr(um, "thoughts_token_count", 0) or 0)
            return {
                "text": resp.text,
                "parsed": getattr(resp, "parsed", None),
                "model": model,
                "input_tokens": tin,
                "output_tokens": tout,
                "cost_usd": _cost(model, tin, tout),
                "seconds": round(time.time() - t0, 2),
                "retries": attempt,
            }
        except errors.APIError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < config.MAX_RETRIES:
                wait = min(30, 2 ** attempt * 2) + random.random()
                print(f"Gemini HTTP {e.code} after {time.time() - t0:.1f}s; retry {attempt + 1} in {wait:.0f}s")
                time.sleep(wait)
                continue
            break
        except Exception as e:  # network problems
            last_err = e
            if attempt < config.MAX_RETRIES:
                print(f"Gemini network error after {time.time() - t0:.1f}s ({type(e).__name__}); retrying")
                time.sleep(2 ** attempt + random.random())
                continue
            break
    raise GeminiUnavailable(f"Gemini call failed after retries: {last_err}")


def diagnose(pack: dict) -> dict:
    """RootCite diagnosis: structured, cited, then checked by the verifier."""
    from .verify import verify
    res = call_gemini(config.DIAGNOSIS_MODEL, render_pack(pack), SYSTEM_PROMPT, Diagnosis)
    parsed = res["parsed"]
    if parsed is None:
        parsed = Diagnosis.model_validate_json(res["text"])
    diag = parsed.model_dump()
    verified = verify(diag, pack)
    usage = {k: res[k] for k in ("model", "input_tokens", "output_tokens", "cost_usd", "seconds", "retries")}
    return {"diagnosis": verified, "usage": usage, "context_chars": len(render_pack(pack))}


def baseline(raw_logs: str) -> dict:
    """The comparison method: one plain prompt with raw logs, no evidence IDs, no verifier."""
    res = call_gemini(config.DIAGNOSIS_MODEL, BASELINE_PROMPT + raw_logs, None, BaselineAnswer)
    parsed = res["parsed"] or BaselineAnswer.model_validate_json(res["text"])
    usage = {k: res[k] for k in ("model", "input_tokens", "output_tokens", "cost_usd", "seconds", "retries")}
    return {"answer": parsed.model_dump(), "usage": usage, "context_chars": len(raw_logs)}


def postmortem(diagnosis: dict, review: dict, pack: dict) -> dict:
    body = (f"{POSTMORTEM_PROMPT}\n\nCONFIRMED DIAGNOSIS:\n{json.dumps(diagnosis, indent=1)}\n\n"
            f"ENGINEER REVIEW:\n{json.dumps(review, indent=1)}\n\nEVIDENCE PACK:\n{render_pack(pack)}")
    res = call_gemini(config.SUMMARY_MODEL, body)
    from .verify import check_postmortem
    return {"markdown": res["text"], "check": check_postmortem(res["text"], pack),
            "usage": {k: res[k] for k in ("model", "input_tokens", "output_tokens", "cost_usd", "seconds")}}
