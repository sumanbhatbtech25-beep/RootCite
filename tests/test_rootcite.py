"""Tests that need no cluster and no API key.   python -m pytest -q"""
import json
from datetime import datetime, timezone

import pytest

from rootcite import actions, collector, diagnose as dg
from rootcite.verify import check_postmortem, verify

FRONTEND_LOGS = "\n".join([
    json.dumps({"severity": "info", "message": "request complete", "http.resp.status": 200}),
    json.dumps({"severity": "error", "message": "request error",
                "error": "could not retrieve cart: rpc error: code = Unavailable desc = dial tcp 10.96.12.5:7070: connect: connection refused"}),
    json.dumps({"severity": "error", "message": "request error",
                "error": "could not retrieve cart: rpc error: code = Unavailable desc = dial tcp 10.96.12.5:7070: connect: connection refused"}),
    "plain text line with timeout after 3000ms",
    json.dumps({"severity": "info", "message": "serving home page"}),
])

PODS = {"items": [
    {"metadata": {"name": "frontend-5d8f7c9b6d-abcde", "labels": {"app": "frontend"}},
     "status": {"phase": "Running", "containerStatuses": [{"ready": True, "restartCount": 0, "state": {"running": {}}}]}},
    {"metadata": {"name": "recommendationservice-6c7d8e9f0a-xyz12", "labels": {"app": "recommendationservice"}},
     "status": {"phase": "Running", "containerStatuses": [{
         "ready": False, "restartCount": 4,
         "state": {"waiting": {"reason": "CrashLoopBackOff"}},
         "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}]}},
]}

DEPLOYS = {"items": [
    {"metadata": {"name": "cartservice"}, "spec": {"replicas": 0, "template": {"spec": {"containers": [
        {"name": "server", "env": [{"name": "REDIS_ADDR", "value": "redis-cart:6379"}],
         "resources": {"limits": {"memory": "128Mi"}}}]}}}, "status": {}},
    {"metadata": {"name": "checkoutservice"}, "spec": {"replicas": 1, "template": {"spec": {"containers": [
        {"name": "server", "env": [{"name": "PAYMENT_SERVICE_ADDR", "value": "paymentservice:9999"},
                                   {"name": "PORT", "value": "5050"}]}]}}},
     "status": {"readyReplicas": 1, "availableReplicas": 1}},
]}


def make_pack():
    items = (collector.deployment_items(DEPLOYS) + collector.config_items(DEPLOYS)
             + collector.pod_items(PODS) + collector.log_items("frontend", FRONTEND_LOGS))
    pack = {"alert": "Frontend 5xx errors rising", "window": "10m", "items": items, "missing_data": []}
    pack["stats"] = collector.pack_stats(pack)
    return pack


# ---------- collector ----------

def test_log_items_filter_dedupe_redact():
    items = collector.log_items("frontend", FRONTEND_LOGS)
    texts = [i["text"] for i in items]
    assert len(items) == 2                         # info lines dropped, two errors merged
    assert items[0]["count"] == 2
    assert "<ip>" in texts[0] and "10.96.12.5" not in texts[0]
    assert items[0]["id"] == "L-frontend-001"


def test_pod_items_detect_oom_and_crashloop():
    items = {i["service"]: i for i in collector.pod_items(PODS)}
    reco = items["recommendationservice"]["text"]
    assert "OOMKilled" in reco and "CrashLoopBackOff" in reco and "restarts=4" in reco


def test_deployment_and_config_items():
    d = {i["id"]: i["text"] for i in collector.deployment_items(DEPLOYS)}
    assert "desired=0" in d["D-cartservice"]
    c = {i["id"]: i["text"] for i in collector.config_items(DEPLOYS)}
    assert c["C-checkoutservice-PAYMENT_SERVICE_ADDR"].endswith("paymentservice:9999")
    assert "C-checkoutservice-PORT" not in c       # only *_ADDR settings
    assert "128Mi" in c["C-cartservice-memlimit"]


def test_event_items_keep_recent_only():
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    ev = {"items": [
        {"type": "Warning", "reason": "BackOff", "message": "Back-off restarting failed container",
         "involvedObject": {"kind": "Pod", "name": "recommendationservice-6c7d8e9f0a-xyz12"},
         "lastTimestamp": "2026-12-01T11:58:00Z", "count": 5},
        {"type": "Warning", "reason": "Old", "message": "old",
         "involvedObject": {"kind": "Pod", "name": "x"}, "lastTimestamp": "2026-12-01T10:00:00Z"},
        {"type": "Normal", "reason": "Pulled", "message": "image pulled",
         "involvedObject": {"kind": "Pod", "name": "frontend-5d8f7c9b6d-abcde"},
         "lastTimestamp": "2026-12-01T11:59:00Z"},
    ]}
    items = collector.event_items(ev, now=now)
    assert [i["id"] for i in items] == ["E-001", "E-002"]
    assert items[0]["service"] == "recommendationservice"


def test_render_pack_has_ids():
    text = collector.render_pack(make_pack())
    assert "[D-cartservice]" in text and "ALERT:" in text


# ---------- verifier ----------

def test_verifier_accepts_valid_and_flags_invalid():
    pack = make_pack()
    diag = {
        "causes": [
            {"service": "frontend", "cause_type": "unknown", "status": "hypothesis", "confidence": 0.3,
             "summary": "made up", "claims": [{"text": "frontend is broken", "evidence_ids": ["L-frontend-999"]}]},
            {"service": "cartservice", "cause_type": "crash", "status": "confirmed", "confidence": 0.9,
             "summary": "cart scaled to zero",
             "claims": [{"text": "cartservice has 0 replicas", "evidence_ids": ["D-cartservice"]},
                        {"text": "frontend cannot reach cart", "evidence_ids": ["L-frontend-001"]}]},
        ],
        "symptoms": [{"text": "frontend errors", "evidence_ids": ["L-frontend-001"]}],
        "missing_data": [], "not_enough_evidence": False,
    }
    out = verify(diag, pack)
    assert out["causes"][0]["service"] == "cartservice"      # verified cause moved to the top
    assert out["causes"][0]["evidence_ok"] is True
    assert out["causes"][1]["evidence_ok"] is False
    assert out["causes"][1]["claims"][0]["invalid_ids"] == ["L-frontend-999"]
    assert out["verifier"]["claims_supported"] == 3 and out["verifier"]["claims_total"] == 4


def test_verifier_rejects_cause_backed_only_by_a_callers_log():
    pack = {"items": [
        {"id": "L-checkoutservice-001", "kind": "log", "service": "checkoutservice", "count": 3,
         "text": "failed to charge card: dial tcp paymentservice:9999: connection refused"},
        {"id": "C-checkoutservice-PAYMENT_SERVICE_ADDR", "kind": "config", "service": "checkoutservice",
         "count": 1, "text": "checkoutservice env PAYMENT_SERVICE_ADDR=paymentservice:9999"}]}
    claim = {"text": "checkout cannot reach payment", "evidence_ids": ["L-checkoutservice-001"]}
    wrong = {"service": "paymentservice", "cause_type": "crash", "status": "hypothesis", "confidence": 0.6,
             "summary": "payment is down", "claims": [claim]}
    right = {"service": "checkoutservice", "cause_type": "bad_config", "status": "confirmed", "confidence": 0.8,
             "summary": "wrong port", "claims": [{"text": "port 9999", "evidence_ids": ["C-checkoutservice-PAYMENT_SERVICE_ADDR"]}]}
    out = verify({"causes": [wrong, right], "symptoms": []}, pack)
    assert [c["service"] for c in out["causes"]] == ["checkoutservice", "paymentservice"]   # verified moves up
    assert out["causes"][1]["evidence_ok"] is False
    assert verify({"causes": [{**wrong, "service": ""}], "symptoms": []}, pack)["causes"][0]["evidence_ok"] is False


def test_postmortem_citation_check():
    pack = make_pack()
    md = ("# Postmortem\nThe cart service had zero replicas so carts failed [D-cartservice].\n"
          "Users saw errors on the cart page for several minutes [L-frontend-001].\n"
          "This sentence cites a fake item that does not exist [X-nothing].")
    chk = check_postmortem(md, pack)
    assert chk["sentences"] == 3 and chk["with_citation"] == 3 and chk["invalid_ids"] == 1


# ---------- actions ----------

@pytest.mark.parametrize("cmd,allowed", [
    ("kubectl scale deployment/cartservice --replicas=1 -n default", True),
    ("rollout undo deployment/checkoutservice", True),
    ("kubectl set resources deployment/adservice --limits=memory=300Mi", True),
    ("kubectl delete deployment cartservice", False),
    ("kubectl delete namespace default", False),
    ("kubectl exec -it frontend -- sh", False),
    ("kubectl get pods", False),
    ("kubectl scale deployment --all --replicas=0", False),
    ("kubectl scale deployment cartservice --replicas=1", True),
    ("kubectl set env deployment/checkoutservice PAYMENT_SERVICE_ADDR=paymentservice:50051", True),
    ("kubectl scale deployment --all=true --replicas=0", False),
    ("kubectl scale deployment/cartservice --replicas=1 --context=prod", False),
    ("kubectl scale deployment/cartservice --replicas=1 --kubeconfig=other.yaml", False),
    ("kubectl scale deployment -l tier=web --replicas=0", False),
    ("kubectl set env deployment/frontend --from=secret/db", False),
    ("kubectl scale deployment/a deployment/b --replicas=0", False),
])
def test_action_allow_list(cmd, allowed):
    ok, _, args = actions.check(cmd)
    assert ok is allowed
    assert "-n" not in args


def test_rollout_dry_run_uses_revision_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(actions, "kubectl", lambda *a, **k: seen.append(a) or "ok")
    actions.dry_run("kubectl rollout undo deployment/checkoutservice --to-revision=2")
    assert seen == [("rollout", "history", "deployment/checkoutservice", "--revision=2")]


# ---------- diagnose with a fake Gemini ----------

def test_diagnose_end_to_end_with_fake_gemini(monkeypatch):
    fake = dg.Diagnosis(
        causes=[dg.Cause(service="cartservice", cause_type="crash", status="confirmed", confidence=0.92,
                         summary="cartservice was scaled to zero replicas",
                         claims=[dg.Claim(text="desired replicas is 0", evidence_ids=["D-cartservice"])])],
        symptoms=[dg.Claim(text="frontend cannot reach the cart", evidence_ids=["L-frontend-001"])],
        proposed_action=dg.Action(description="Scale cart back up",
                                  command="kubectl scale deployment/cartservice --replicas=1", risk="low"),
    )
    monkeypatch.setattr(dg, "call_gemini", lambda *a, **k: {
        "text": fake.model_dump_json(), "parsed": fake, "model": "fake", "input_tokens": 1200,
        "output_tokens": 300, "cost_usd": 0.0045, "seconds": 1.2, "retries": 0})
    res = dg.diagnose(make_pack())
    d = res["diagnosis"]
    assert d["causes"][0]["evidence_ok"] and d["verifier"]["support_rate"] == 1.0
    ok, _, _ = actions.check(d["proposed_action"]["command"])
    assert ok

    import evaluate
    s = evaluate.score_rootcite(res, {"service": "cartservice", "cause_type": "crash"})
    assert s["top1_service"] and s["top1_type"] and s["top_cause_verified"]


def test_scoring_wrong_empty_and_baseline():
    import evaluate
    known = {"service": "cartservice", "cause_type": "crash"}
    verifier = {"top_cause_verified": True, "support_rate": 1.0}
    second = {"diagnosis": {"causes": [{"service": "frontend", "cause_type": "latency"},
                                       {"service": "cartservice", "cause_type": "crash"}], "verifier": verifier}}
    s = evaluate.score_rootcite(second, known)
    assert not s["top1_service"] and s["top3_service"] and not s["top1_type"]
    empty = evaluate.score_rootcite({"diagnosis": {"causes": [], "verifier": verifier}}, known)
    assert not empty["top1_service"] and not empty["top3_service"] and not empty["top1_type"]
    b = evaluate.score_baseline({"answer": {"service": "frontend", "cause_type": "crash"}}, known)
    assert not b["top1_service"] and not b["top3_service"] and b["top1_type"] and not b["top_cause_verified"]


def test_average_skips_failed_runs_for_time():
    import evaluate
    rows = [{"seconds": "6.0", "top1_service": True, "error": ""},
            {"seconds": "0", "top1_service": False, "error": "Gemini unavailable"}]
    ok = [x for x in rows if not x["error"]]
    assert evaluate.average(ok, "seconds") == 6.0          # the failed 0 s run does not halve the time
    assert evaluate.average(rows, "top1_service") == 0.5   # but it still counts as a miss
    assert evaluate.average([], "seconds") == 0.0


def test_run_one_undoes_fault_when_interrupted(monkeypatch):
    import run_scenario
    undone = []
    monkeypatch.setattr(run_scenario.faults, "wait_healthy", lambda *a: True)
    monkeypatch.setattr(run_scenario.faults, "inject", lambda s: "scaled")
    monkeypatch.setattr(run_scenario.faults, "undo", lambda s: undone.append(s["id"]) or "scaled")

    def ctrl_c(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(run_scenario.time, "sleep", ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        run_scenario.run_one({"id": "crash-cart", "fault_type": "crash", "target": "cartservice", "alert": "x"})
    assert undone == ["crash-cart"]


def test_raw_logs_dump_gives_every_service_a_share(monkeypatch):
    names = ["adservice", "cartservice", "frontend"]
    monkeypatch.setattr(collector, "kubectl_json", lambda *a: {"items": [{"metadata": {"name": n}} for n in names]})
    monkeypatch.setattr(collector, "kubectl", lambda *a, **k: "x" * 100000 if "deployment/adservice" in a else "cart down\n")
    text = collector.raw_logs_dump(max_chars=60000)
    assert all(f"===== {n} =====" in text for n in names)   # a chatty service cannot push out the rest
    assert "cart down" in text and len(text) <= 60000


def test_call_gemini_retries_timeout_and_counts_thinking(monkeypatch):
    from types import SimpleNamespace
    calls = []

    def generate_content(model, contents, config):
        calls.append(config)
        if len(calls) == 1:
            raise TimeoutError("stalled request")
        um = SimpleNamespace(prompt_token_count=100, candidates_token_count=10, thoughts_token_count=50)
        return SimpleNamespace(text="OK", parsed=None, usage_metadata=um)

    monkeypatch.setattr(dg, "_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr(dg.time, "sleep", lambda s: None)
    r = dg.call_gemini("gemini-3.5-flash", "Reply OK")
    assert r["text"] == "OK" and r["retries"] == 1
    assert r["output_tokens"] == 60  # thinking tokens are billed as output
    assert calls[0].thinking_config.thinking_level is not None


def test_schema_converts_for_gemini():
    """The Pydantic schema must be accepted by the google-genai SDK."""
    from google.genai import types
    cfg = types.GenerateContentConfig(response_mime_type="application/json", response_schema=dg.Diagnosis,
                                      temperature=0)
    assert cfg.response_schema is dg.Diagnosis
