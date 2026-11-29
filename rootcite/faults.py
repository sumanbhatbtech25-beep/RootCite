"""Inject and undo faults described in scenarios/*.yaml. Each scenario knows its true cause."""
import time
from pathlib import Path

import yaml

from . import config
from .kube import kubectl, kubectl_json


def load_scenarios() -> list[dict]:
    out = []
    for p in sorted(config.SCENARIOS_DIR.glob("*.yaml")):
        s = yaml.safe_load(p.read_text(encoding="utf-8"))
        s["_file"] = p.name
        out.append(s)
    return out


def get_scenario(scenario_id: str) -> dict:
    for s in load_scenarios():
        if s["id"] == scenario_id:
            return s
    raise KeyError(f"No scenario with id {scenario_id}")


def _chaos_manifest(s: dict) -> Path:
    """Write a Chaos Mesh NetworkChaos manifest for a latency scenario."""
    path = config.CHAOS_DIR / f"{s['id']}.yaml"
    manifest = {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "NetworkChaos",
        "metadata": {"name": f"rootcite-{s['id']}", "namespace": config.NAMESPACE},
        "spec": {
            "action": "delay",
            "mode": "all",
            "selector": {"namespaces": [config.NAMESPACE], "labelSelectors": {"app": s["target"]}},
            "delay": {"latency": s.get("latency", "2000ms"), "jitter": "200ms", "correlation": "50"},
            "duration": s.get("duration", "15m"),
        },
    }
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return path


def inject(s: dict) -> str:
    t, target = s["fault_type"], s["target"]
    if t == "crash":
        return kubectl("scale", f"deployment/{target}", "--replicas=0")
    if t == "bad_config":
        return kubectl("set", "env", f"deployment/{target}", f"{s['env_var']}={s['bad_value']}")
    if t == "resource_exhaustion":
        return kubectl("set", "resources", f"deployment/{target}", f"--limits=memory={s.get('memory_limit', '20Mi')}",
                       f"--requests=memory={s.get('memory_limit', '20Mi')}")
    if t == "latency":
        return kubectl("apply", "-f", str(_chaos_manifest(s)))
    raise ValueError(f"Unknown fault type {t}")


def undo(s: dict) -> str:
    t, target = s["fault_type"], s["target"]
    if t == "crash":
        return kubectl("scale", f"deployment/{target}", "--replicas=1")
    if t in ("bad_config", "resource_exhaustion"):
        return kubectl("rollout", "undo", f"deployment/{target}")
    if t == "latency":
        return kubectl("delete", "-f", str(_chaos_manifest(s)), "--ignore-not-found=true")
    raise ValueError(f"Unknown fault type {t}")


def wait_healthy(timeout_s: int = 300) -> bool:
    """Wait until every deployment has its desired replicas available."""
    end = time.time() + timeout_s
    while time.time() < end:
        ok = True
        for d in kubectl_json("get", "deployments").get("items", []):
            want = d.get("spec", {}).get("replicas", 1)
            have = d.get("status", {}).get("availableReplicas", 0) or 0
            if have < want:
                ok = False
                break
        if ok:
            return True
        time.sleep(5)
    return False


OB_MANIFEST = ("https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/"
               "v0.10.7/release/kubernetes-manifests.yaml")   # same version setup_cluster.ps1 installs


def reset_all() -> str:
    """Put every service back to Google's original settings and remove chaos experiments."""
    out = []
    for f in config.CHAOS_DIR.glob("*.yaml"):
        out.append(kubectl("delete", "-f", str(f), "--ignore-not-found=true"))
    out.append(kubectl("apply", "-f", OB_MANIFEST, timeout=120))
    return "\n".join(out)
