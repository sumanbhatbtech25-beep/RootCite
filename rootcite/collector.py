"""Builds an evidence pack: a small, numbered set of facts about the cluster.

Every item gets a stable ID (e.g. L-checkoutservice-003) that Gemini must cite.
Only filtered, de-duplicated and redacted data goes in, so the prompt stays small.
"""
import json
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from . import config
from .kube import KubeError, kubectl, kubectl_json

KEYWORDS = re.compile(
    r"error|fail|refused|timeout|timed out|deadline|unavailable|exception|panic|"
    r"oom|killed|unreachable|no such host|reset by peer|warn|5\d\d\b|backoff",
    re.I,
)
REDACTIONS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<email>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<ip>"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+"), r"\1=<redacted>"),
    (re.compile(r"\b[A-Za-z0-9_]{32,}\b"), "<long-token>"),
]
NORMALISE = re.compile(r"\b[0-9a-f]{8,}\b|\b\d+(\.\d+)?(ms|s)?\b", re.I)


def redact(text: str) -> str:
    for pattern, repl in REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def short(text: str, n: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


# ---------- pure parsing functions (unit-tested, no cluster needed) ----------

def parse_log_line(line: str) -> tuple[str, str]:
    """Return (severity, message). Online Boutique services log JSON; fall back to raw text."""
    line = line.strip()
    if line.startswith("{"):
        try:
            obj = json.loads(line)
            sev = str(obj.get("severity") or obj.get("level") or "").lower()
            msg = obj.get("message") or obj.get("msg") or line
            if "error" in obj and obj["error"] not in (None, ""):
                msg = f"{msg} | error: {obj['error']}"
            return sev, str(msg)
        except json.JSONDecodeError:
            pass
    return "", line


def interesting(sev: str, msg: str) -> bool:
    if sev in ("error", "warning", "warn", "fatal", "critical", "50", "60"):
        return True
    return bool(KEYWORDS.search(msg))


def log_items(service: str, raw_logs: str, prefix: str = "L") -> list[dict]:
    """Filter, de-duplicate (counting repeats) and redact one service's logs."""
    groups: "OrderedDict[str, dict]" = OrderedDict()
    for line in raw_logs.splitlines():
        if not line.strip():
            continue
        sev, msg = parse_log_line(line)
        if not interesting(sev, msg):
            continue
        msg = short(redact(msg))   # redact first, so a cut cannot shorten a secret below the token rule
        key = NORMALISE.sub("#", msg)
        if key in groups:
            groups[key]["count"] += 1
        else:
            groups[key] = {"severity": sev or "?", "text": msg, "count": 1}
    items = []
    for n, g in enumerate(groups.values(), start=1):
        items.append({
            "id": f"{prefix}-{service}-{n:03d}",
            "kind": "log",
            "service": service,
            "text": f"[{g['severity']}] {g['text']}",
            "count": g["count"],
        })
    return items


def pod_items(pods_json: dict) -> list[dict]:
    items = []
    for pod in pods_json.get("items", []):
        meta, status = pod.get("metadata", {}), pod.get("status", {})
        app = meta.get("labels", {}).get("app", meta.get("name", "?"))
        restarts, problems = 0, []
        for cs in status.get("containerStatuses", []) or []:
            restarts += cs.get("restartCount", 0)
            waiting = (cs.get("state") or {}).get("waiting")
            if waiting:
                problems.append(f"waiting: {waiting.get('reason')}")
            last = (cs.get("lastState") or {}).get("terminated")
            if last:
                problems.append(f"last terminated: {last.get('reason')} (exit {last.get('exitCode')})")
            if not cs.get("ready", False):
                problems.append("not ready")
        text = f"pod {meta.get('name')} phase={status.get('phase')} restarts={restarts}"
        if problems:
            text += " | " + "; ".join(problems)
        items.append({"id": f"P-{meta.get('name')}", "kind": "pod", "service": app,
                      "text": text, "count": 1, "restarts": restarts})
    return items


def deployment_items(deploy_json: dict) -> list[dict]:
    items = []
    for d in deploy_json.get("items", []):
        name = d["metadata"]["name"]
        spec, st = d.get("spec", {}), d.get("status", {})
        text = (f"deployment {name} desired={spec.get('replicas', 0)} "
                f"ready={st.get('readyReplicas', 0)} available={st.get('availableReplicas', 0)}")
        items.append({"id": f"D-{name}", "kind": "deployment", "service": name, "text": text, "count": 1})
    return items


def config_items(deploy_json: dict) -> list[dict]:
    """Service addresses and memory limits: the settings most faults break."""
    items = []
    for d in deploy_json.get("items", []):
        name = d["metadata"]["name"]
        for c in d.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
            for env in c.get("env", []) or []:
                if env.get("name", "").endswith("_ADDR") and "value" in env:
                    items.append({"id": f"C-{name}-{env['name']}", "kind": "config", "service": name,
                                  "text": f"{name} env {env['name']}={env['value']}", "count": 1})
            mem = ((c.get("resources") or {}).get("limits") or {}).get("memory")
            if mem:
                items.append({"id": f"C-{name}-memlimit", "kind": "config", "service": name,
                              "text": f"{name} container {c.get('name')} memory limit={mem}", "count": 1})
    return items


def _event_time(ev: dict) -> datetime | None:
    for key in ("lastTimestamp", "eventTime", "firstTimestamp"):
        v = ev.get(key)
        if v:
            try:
                return datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                pass
    return None


def event_items(events_json: dict, since_minutes: int = 15, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=since_minutes)
    rows = []
    for ev in events_json.get("items", []):
        t = _event_time(ev)
        if t and t < cutoff:
            continue
        if ev.get("type") != "Warning" and ev.get("reason") not in (
                "ScalingReplicaSet", "Killing", "Started", "Pulled", "SuccessfulDelete", "SuccessfulCreate"):
            continue
        obj = ev.get("involvedObject", {})
        name = obj.get("name", "?")
        service = re.sub(r"-[a-z0-9]{8,10}(-[a-z0-9]{5})?$", "", name)
        rows.append((t or now, {
            "kind": "event", "service": service,
            "text": short(f"{ev.get('type')} {ev.get('reason')} {obj.get('kind')}/{name}: {ev.get('message', '')}"),
            "count": ev.get("count", 1) or 1,
            "time": (t or now).isoformat(timespec="seconds"),
        }))
    rows.sort(key=lambda r: r[0])
    rows = rows[-config.MAX_EVENT_ITEMS:]
    return [{"id": f"E-{i:03d}", **r} for i, (_, r) in enumerate(rows, start=1)]


def metric_items(top_text: str) -> list[dict]:
    items = []
    for line in top_text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3:
            pod, cpu, mem = parts[0], parts[1], parts[2]
            service = re.sub(r"-[a-z0-9]{8,10}-[a-z0-9]{5}$", "", pod)
            items.append({"id": f"M-{pod}", "kind": "metric", "service": service,
                          "text": f"pod {pod} cpu={cpu} memory={mem}", "count": 1})
    return items


# ---------- live collection ----------

def collect(alert: str, since: str | None = None) -> dict:
    """Read the cluster and return an evidence pack. Missing data is recorded, never hidden."""
    since = since or config.LOG_WINDOW
    items, missing = [], []

    deploy_json = pods_json = {}
    try:
        deploy_json = kubectl_json("get", "deployments")
        items += deployment_items(deploy_json)
        items += config_items(deploy_json)
    except KubeError as e:
        missing.append(f"deployments: {e}")
    try:
        pods_json = kubectl_json("get", "pods")
        items += pod_items(pods_json)
    except KubeError as e:
        missing.append(f"pods: {e}")
    try:
        items += event_items(kubectl_json("get", "events"))
    except KubeError as e:
        missing.append(f"events: {e}")
    try:
        items += metric_items(kubectl("top", "pods"))
    except KubeError:
        missing.append("metrics: metrics-server not available (kubectl top pods failed)")

    log_budget = config.MAX_LOG_ITEMS
    for d in deploy_json.get("items", []):
        name = d["metadata"]["name"]
        if name == "loadgenerator":
            continue
        try:
            raw = kubectl("logs", f"deployment/{name}", f"--since={since}",
                          f"--tail={config.LOG_TAIL}", "--all-containers=true", timeout=30)
            got = log_items(name, raw)
        except KubeError as e:
            got = []
            missing.append(f"logs for {name}: {short(str(e), 160)}")
        items += got[:max(0, log_budget)]
        log_budget -= len(got)

    # crash output of restarted containers
    for p in pod_items(pods_json):
        if p.get("restarts", 0) > 0:
            pod_name = p["id"][2:]
            try:
                raw = kubectl("logs", pod_name, "--previous", "--tail=60", "--all-containers=true", timeout=30)
                items += log_items(p["service"], raw, prefix="LP")[:10]
            except KubeError:
                pass

    pack = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "namespace": config.NAMESPACE,
        "alert": alert,
        "window": since,
        "items": items,
        "missing_data": missing,
    }
    pack["stats"] = pack_stats(pack)
    return pack


def pack_stats(pack: dict) -> dict:
    kinds: dict[str, int] = {}
    for it in pack["items"]:
        kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
    return {"items": len(pack["items"]), "by_kind": kinds, "chars": len(render_pack(pack))}


def render_pack(pack: dict) -> str:
    """The text Gemini sees: one line per evidence item."""
    lines = [f"ALERT: {pack['alert']}", f"WINDOW: last {pack['window']}", "EVIDENCE:"]
    for it in pack["items"]:
        rep = f" (x{it['count']})" if it.get("count", 1) > 1 else ""
        lines.append(f"[{it['id']}] ({it['kind']}, {it['service']}) {it['text']}{rep}")
    if pack.get("missing_data"):
        lines.append("MISSING DATA: " + "; ".join(pack["missing_data"]))
    return "\n".join(lines)


def raw_logs_dump(since: str | None = None, max_chars: int = 60000) -> str:
    """Unfiltered logs, used only by the baseline for comparison."""
    since = since or config.LOG_WINDOW
    out = []
    deps = kubectl_json("get", "deployments").get("items", [])
    share = max_chars // max(1, len(deps))  # equal share, so one chatty service cannot push out the rest
    for d in deps:
        name = d["metadata"]["name"]
        try:
            raw = kubectl("logs", f"deployment/{name}", f"--since={since}", "--tail=200",
                          "--all-containers=true", timeout=30)
            out.append(f"===== {name} =====\n{raw[-share:]}")
        except KubeError as e:
            out.append(f"===== {name} ===== (no logs: {short(str(e), 120)})")
    text = redact("\n".join(out))
    return text[:max_chars]
