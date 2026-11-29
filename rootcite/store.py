"""Save and load runs as JSON files under runs/<run_id>/."""
import json
from datetime import datetime

from . import config


def new_run_id(label: str) -> str:
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{label}"


def run_dir(run_id: str):
    d = config.RUNS_DIR / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def save(run_id: str, name: str, obj) -> None:
    (run_dir(run_id) / f"{name}.json").write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")


def load(run_id: str, name: str):
    p = config.RUNS_DIR / run_id / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def list_runs() -> list[str]:
    return sorted((p.name for p in config.RUNS_DIR.iterdir() if p.is_dir() and (p / "pack.json").exists()),
                  reverse=True)


def append_log(name: str, row: dict) -> None:
    with open(config.RUNS_DIR / f"{name}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")
