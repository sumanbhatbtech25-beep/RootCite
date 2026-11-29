"""Central settings for RootCite. Change values here, not inside the modules."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Kubernetes
NAMESPACE = os.getenv("ROOTCITE_NAMESPACE", "default")
KUBECTL = os.getenv("KUBECTL", "kubectl")
LOG_WINDOW = os.getenv("ROOTCITE_LOG_WINDOW", "10m")   # how far back to read logs
LOG_TAIL = 400                                         # max lines read per deployment
MAX_LOG_ITEMS = 120                                    # cap on log evidence items in one pack
MAX_EVENT_ITEMS = 60

# Gemini (check https://ai.google.dev/gemini-api/docs/pricing before the finale)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
DIAGNOSIS_MODEL = os.getenv("ROOTCITE_DIAGNOSIS_MODEL", "gemini-3.5-flash")
SUMMARY_MODEL = os.getenv("ROOTCITE_SUMMARY_MODEL", "gemini-3.1-flash-lite")
MAX_RETRIES = 3
# Gemini 3.x "thinks" before answering; the default level made a one-word reply take 24-110 s.
THINKING_LEVEL = os.getenv("ROOTCITE_THINKING_LEVEL", "low")   # minimal | low | medium | high
GEMINI_TIMEOUT_S = 60   # a stalled request is cut off and retried instead of hanging forever

# Paid-tier list prices in USD per 1M tokens, used only to estimate cost per incident.
# On the free tier your real cost is 0; report both in your results.
PRICES = {
    "gemini-3.5-flash": {"input": 1.50, "output": 9.00},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
}

# Folders
RUNS_DIR = ROOT / "runs"            # saved evidence packs, diagnoses, reviews
SCENARIOS_DIR = ROOT / "scenarios"
CHAOS_DIR = ROOT / "chaos"
RUNS_DIR.mkdir(exist_ok=True)
