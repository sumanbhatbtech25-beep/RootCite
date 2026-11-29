"""The citation verifier: RootCite's core idea.

Gemini's answer is never shown as-is. Every claim is checked against the evidence pack:
- cited IDs must exist in the pack,
- a cause must cite at least one item from its own service, not only callers that mention it,
- a cause with no valid evidence is marked unsupported and moved down.
"""
import re

ID_IN_TEXT = re.compile(r"\[([A-Z]{1,2}-[A-Za-z0-9_.\-]+)\]")


def _index(pack: dict) -> dict:
    return {it["id"]: it for it in pack["items"]}


def check_claim(claim: dict, idx: dict) -> dict:
    ids = claim.get("evidence_ids", []) or []
    valid = [i for i in ids if i in idx]
    invalid = [i for i in ids if i not in idx]
    return {**claim, "valid_ids": valid, "invalid_ids": invalid,
            "supported": bool(valid) and not invalid}


def verify(diag: dict, pack: dict) -> dict:
    idx = _index(pack)
    out = dict(diag)
    total = supported = 0
    causes = []
    for cause in diag.get("causes", []):
        claims = [check_claim(c, idx) for c in cause.get("claims", [])]
        total += len(claims)
        supported += sum(c["supported"] for c in claims)
        cited = {i for c in claims for i in c["valid_ids"]}
        # Evidence must come from the service itself (its deployment, config, pods, events, metrics or logs).
        # A caller's log that only names it, like "dial paymentservice:9999 refused", is a symptom, not proof.
        own_evidence = any(idx[i]["service"] == cause["service"] for i in cited)
        ok = any(c["supported"] for c in claims) and own_evidence
        causes.append({**cause, "claims": claims, "evidence_ok": ok,
                       "verifier_note": "" if ok else
                       "No evidence from this service itself was cited; treat as unverified."})
    # verified causes first, keep Gemini's order inside each group
    causes.sort(key=lambda c: not c["evidence_ok"])
    out["causes"] = causes
    out["symptoms"] = [check_claim(s, idx) for s in diag.get("symptoms", [])]
    total += len(out["symptoms"])
    supported += sum(s["supported"] for s in out["symptoms"])
    out["verifier"] = {
        "claims_total": total,
        "claims_supported": supported,
        "support_rate": round(supported / total, 3) if total else 0.0,
        "top_cause_verified": bool(causes) and causes[0]["evidence_ok"],
    }
    return out


def check_postmortem(markdown: str, pack: dict) -> dict:
    """Share of postmortem sentences that end with at least one valid evidence ID."""
    idx = _index(pack)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", markdown)
                 if len(s.strip()) > 25 and not s.strip().startswith("#")]
    cited = bad = 0
    for s in sentences:
        ids = ID_IN_TEXT.findall(s)
        if ids:
            cited += 1
            bad += sum(1 for i in ids if i not in idx)
    return {"sentences": len(sentences), "with_citation": cited, "invalid_ids": bad}
