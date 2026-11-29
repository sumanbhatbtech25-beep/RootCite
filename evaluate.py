"""Compare RootCite with the baseline on every saved scenario run.

    python evaluate.py            # uses cached answers where they exist
    python evaluate.py --force    # call Gemini again for every run
    python evaluate.py RUN_ID ...  # score only these runs (rewrites runs/results.csv with just them)

Writes runs/results.csv and prints a summary. Failed runs count as misses.
"""
import argparse
import csv

from rootcite import config, store
from rootcite.diagnose import baseline, diagnose


def score_rootcite(diag: dict, known: dict) -> dict:
    causes = diag["diagnosis"]["causes"]
    services = [c["service"] for c in causes]
    top = causes[0] if causes else {}
    return {
        "top1_service": bool(services) and services[0] == known["service"],
        "top3_service": known["service"] in services[:3],
        "top1_type": bool(top) and top.get("cause_type") == known["cause_type"],
        "top_cause_verified": diag["diagnosis"]["verifier"]["top_cause_verified"],
        "support_rate": diag["diagnosis"]["verifier"]["support_rate"],
    }


def score_baseline(b: dict, known: dict) -> dict:
    ans = b["answer"]
    return {
        "top1_service": ans["service"] == known["service"],
        "top3_service": ans["service"] == known["service"],  # baseline gives one answer
        "top1_type": ans["cause_type"] == known["cause_type"],
        "top_cause_verified": False,  # baseline has no citations to verify
        "support_rate": 0.0,
    }


def average(rows: list[dict], key: str) -> float:
    """Accuracy is averaged over every run (a failure is a miss); time, tokens and cost
    only over runs that got an answer, so failed calls saved as 0 s and $0 do not flatter a method."""
    return sum(float(x[key]) for x in rows) / len(rows) if rows else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", choices=["rootcite", "baseline"], default=None)
    ap.add_argument("runs", nargs="*", help="score only these run ids (default: every saved run)")
    a = ap.parse_args()

    rows = []
    for run_id in sorted(a.runs or store.list_runs()):
        scen = store.load(run_id, "scenario")
        if not scen:
            print(f"skipped {run_id}: no scenario answer key (live run or wrong id)")
            continue
        pack = store.load(run_id, "pack")
        known = scen["known_cause"]
        raw_path = config.RUNS_DIR / run_id / "raw_logs.txt"
        for method in ("rootcite", "baseline"):
            if a.only and method != a.only:
                continue
            cached = None if a.force else store.load(run_id, method)
            row = {"run": run_id, "scenario": scen["id"], "fault_type": scen["fault_type"],
                   "true_service": known["service"], "method": method}
            try:
                if cached is None:
                    if method == "rootcite":
                        cached = diagnose(pack)
                    else:
                        cached = baseline(raw_path.read_text(encoding="utf-8"))
                    store.save(run_id, method, cached)
                s = score_rootcite(cached, known) if method == "rootcite" else score_baseline(cached, known)
                pred = (cached["diagnosis"]["causes"][0]["service"] if method == "rootcite"
                        and cached["diagnosis"]["causes"] else cached.get("answer", {}).get("service", ""))
                row |= s | {"predicted": pred, **{k: cached["usage"][k] for k in
                            ("input_tokens", "output_tokens", "cost_usd", "seconds", "retries")},
                            "context_chars": cached["context_chars"], "error": ""}
            except Exception as e:  # every failure is reported as a miss
                row |= {"top1_service": False, "top3_service": False, "top1_type": False,
                        "top_cause_verified": False, "support_rate": 0.0, "predicted": "",
                        "input_tokens": 0, "output_tokens": 0, "cost_usd": 0, "seconds": 0,
                        "retries": 0, "context_chars": 0, "error": str(e)[:200]}
            rows.append(row)
            print(f"{run_id:45} {method:9} predicted={row['predicted']:24} "
                  f"top1={'Y' if row['top1_service'] else 'n'} {row['error']}")

    if not rows:
        print("No scenario runs found. Run `python run_scenario.py --all` first.")
        return
    out = config.RUNS_DIR / "results.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print("\nSUMMARY (share of runs)")
    print(f"{'method':10}{'runs':>6}{'failed':>8}{'top-1':>8}{'top-3':>8}{'type':>8}{'avg s':>8}"
          f"{'avg tok in':>12}{'avg $':>10}")
    for method in ("rootcite", "baseline"):
        r = [x for x in rows if x["method"] == method]
        if not r:
            continue
        ok = [x for x in r if not x["error"]]
        print(f"{method:10}{len(r):>6}{len(r) - len(ok):>8}{average(r, 'top1_service'):>8.0%}"
              f"{average(r, 'top3_service'):>8.0%}{average(r, 'top1_type'):>8.0%}{average(ok, 'seconds'):>8.1f}"
              f"{average(ok, 'input_tokens'):>12.0f}{average(ok, 'cost_usd'):>10.5f}")
    print("\nBy fault type (RootCite top-1):")
    for ft in sorted({x["fault_type"] for x in rows}):
        r = [x for x in rows if x["method"] == "rootcite" and x["fault_type"] == ft]
        if r:
            print(f"  {ft:22} {sum(x['top1_service'] for x in r)}/{len(r)}")
    print(f"\nSaved {out}")


if __name__ == "__main__":
    main()
