"""Break the shop on purpose, collect evidence, then fix it again.

Examples (PowerShell, inside the RootCite folder with the venv active):
    python run_scenario.py --list
    python run_scenario.py crash-cart
    python run_scenario.py --all
    python run_scenario.py --reset            # restore every service to normal
"""
import argparse
import sys
import time

from rootcite import faults, store
from rootcite.collector import collect, raw_logs_dump
from rootcite.kube import KubeError


def run_one(s: dict, keep_fault: bool = False) -> str:
    print(f"\n=== {s['id']}  ({s['fault_type']} on {s['target']}) ===")
    print("Checking the shop is healthy first...")
    if not faults.wait_healthy(180):
        print("  Warning: not every deployment is healthy before injecting. Results may be noisy.")
    run_id = store.new_run_id(s["id"])
    print("Injecting fault...")
    print(" ", faults.inject(s).strip())
    t_inject = time.time()
    try:
        wait = int(s.get("wait_seconds", 120))
        print(f"Waiting {wait}s for symptoms to appear (the load generator keeps sending traffic)...")
        time.sleep(wait)
        print("Collecting evidence pack...")
        pack = collect(s["alert"])
        raw = raw_logs_dump()
        store.save(run_id, "pack", pack)
        store.save(run_id, "scenario", {k: v for k, v in s.items() if not k.startswith("_")}
                   | {"injected_at_epoch": t_inject})
        (store.run_dir(run_id) / "raw_logs.txt").write_text(raw, encoding="utf-8")
        print(f"  {pack['stats']['items']} evidence items, {pack['stats']['chars']} characters "
              f"(raw logs for baseline: {len(raw)} characters)")
        if pack["missing_data"]:
            print("  Missing data:", "; ".join(pack["missing_data"]))
    finally:
        # Runs even on Ctrl+C or a failed kubectl call, so the next run starts from a healthy shop.
        if keep_fault:
            print("Leaving the fault in place (--keep). Run with --reset when done.")
        else:
            print("Undoing fault...")
            print(" ", faults.undo(s).strip())
            print("Waiting for the shop to recover...")
            print("  healthy" if faults.wait_healthy(300) else "  still recovering; check `kubectl get pods`")
    print(f"Saved run: runs/{run_id}")
    return run_id


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", nargs="?", help="scenario id, e.g. crash-cart")
    ap.add_argument("--all", action="store_true", help="run every scenario one after another")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--keep", action="store_true", help="do not undo the fault (for live demos)")
    ap.add_argument("--reset", action="store_true", help="restore all services and remove chaos")
    a = ap.parse_args()
    try:
        if a.list:
            for s in faults.load_scenarios():
                print(f"{s['id']:28} {s['fault_type']:20} {s['target']}")
        elif a.reset:
            print(faults.reset_all())
        elif a.all:
            for s in faults.load_scenarios():
                run_one(s)
        elif a.scenario:
            run_one(faults.get_scenario(a.scenario), keep_fault=a.keep)
        else:
            ap.print_help()
    except KubeError as e:
        sys.exit(f"Cluster problem: {e}")


if __name__ == "__main__":
    main()
