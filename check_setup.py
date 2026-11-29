"""Check that everything RootCite needs is working.   python check_setup.py"""
import sys

from rootcite import config
from rootcite.kube import KubeError, kubectl, kubectl_json

ok = True


def report(name, passed, detail=""):
    global ok
    ok &= passed
    print(f"[{'OK ' if passed else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}")


print(f"Python {sys.version.split()[0]}")
report("Python 3.10 or newer", sys.version_info >= (3, 10))

try:
    deps = kubectl_json("get", "deployments").get("items", [])
    names = {d["metadata"]["name"] for d in deps}
    report("kubectl can reach the cluster", True, f"{len(deps)} deployments")
    report("Online Boutique deployed", {"frontend", "checkoutservice", "cartservice"} <= names)
    down = [d["metadata"]["name"] for d in deps
            if (d.get("status", {}).get("availableReplicas") or 0) < d.get("spec", {}).get("replicas", 1)]
    report("All services available", not down, ", ".join(down))
except KubeError as e:
    report("kubectl can reach the cluster", False, str(e))

try:
    kubectl("top", "pods")
    report("metrics-server (kubectl top)", True)
except KubeError:
    report("metrics-server (kubectl top)", False, "optional; may need a minute after install")

try:
    kubectl("get", "crd", "networkchaos.chaos-mesh.org")
    report("Chaos Mesh installed", True)
except KubeError:
    report("Chaos Mesh installed", False, "optional; needed only for latency scenarios")

if not config.GEMINI_API_KEY:
    report("GEMINI_API_KEY in .env", False, "copy .env.example to .env and paste your key")
else:
    try:
        from rootcite.diagnose import call_gemini
        r = call_gemini(config.DIAGNOSIS_MODEL, "Reply with the single word OK.")
        report(f"Gemini call ({config.DIAGNOSIS_MODEL})", True, f"replied {r['text'].strip()[:20]!r} in {r['seconds']}s")
    except Exception as e:
        report(f"Gemini call ({config.DIAGNOSIS_MODEL})", False, str(e)[:200])

print("\nAll good." if ok else "\nFix the FAIL lines above (optional ones can wait).")
