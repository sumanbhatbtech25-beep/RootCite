# RootCite

**Evidence-cited incident investigation with Gemini.** RootCite finds why a microservices app broke, cites the exact log line, event, config value or metric behind every claim, checks those citations in code, and changes nothing without a human's approval.

Built for CODERED'26 · Track 1 (Niveus Solutions) · PS 02: AI Incident Investigation for Cloud-Native Systems.

## How it works

1. **Alert** → a fault is injected into [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) running on a local kind cluster.
2. **Collect** (`rootcite/collector.py`) → deployments, pods, events, `*_ADDR` config, memory limits, metrics and filtered error logs. Each item gets an evidence ID such as `L-frontend-003`, `D-cartservice`, `E-004`. Logs are de-duplicated and redacted (IPs, emails, tokens).
3. **Diagnose** (`rootcite/diagnose.py`) → Gemini returns up to 3 ranked causes in a fixed JSON schema. Every claim must cite evidence IDs.
4. **Verify** (`rootcite/verify.py`) → every cited ID is checked against the pack. Causes without valid evidence about their service are marked unverified and moved down.
5. **Review** (`app.py`) → the engineer confirms, corrects or rejects.
6. **Approve** (`rootcite/actions.py`) → a proposed kubectl fix is allow-listed, dry-run first, and only runs after explicit approval. Only `rollout undo/restart`, `scale` and `set resources/env`, the flags `--replicas`, `--limits`, `--requests` and `--to-revision`, and exactly one `deployment/<name>` are accepted; everything else (delete, exec, `--all`, `--context`, selectors) is blocked.
7. **Postmortem** → evidence-linked Markdown, with a check of how many sentences cite valid evidence.
8. **Evaluate** (`evaluate.py`) → RootCite vs a baseline (one plain Gemini prompt with raw logs) on the same scenarios: top-1/top-3 accuracy, cause type, time, tokens, estimated cost, and every miss.

### Where Gemini is used

| Feature | Model | File |
| --- | --- | --- |
| Root-cause diagnosis (structured JSON) | `gemini-3.5-flash` | `rootcite/diagnose.py` → `diagnose()` |
| Baseline for comparison | `gemini-3.5-flash` | `rootcite/diagnose.py` → `baseline()` |
| Postmortem draft | `gemini-3.1-flash-lite` | `rootcite/diagnose.py` → `postmortem()` |

Models are set in `rootcite/config.py` or `.env`. Calls retry at most 3 times with backoff on HTTP 429/5xx, then show a clear "Gemini unavailable" state.

All calls use thinking level `low` (`ROOTCITE_THINKING_LEVEL`); Gemini's default level made even a one-word reply take 24 s or more. Each request is cut off after 60 s and retried, so a stalled call cannot hang the dashboard.

## Setup on Windows

Needs: Docker Desktop (running), kind, kubectl, Python 3.10+, optionally Helm (for latency faults).

```powershell
winget install -e --id Docker.DockerDesktop
winget install -e --id Kubernetes.kind
winget install -e --id Kubernetes.kubectl
winget install -e --id Helm.Helm
```

Then, from this folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_python.ps1     # venv + packages + .env
notepad .env                                                     # paste GEMINI_API_KEY
powershell -ExecutionPolicy Bypass -File .\setup_cluster.ps1    # cluster + shop + metrics + Chaos Mesh
.\.venv\Scripts\Activate.ps1
python check_setup.py                                            # everything should say OK
```

## Use it

```powershell
python run_scenario.py --list          # the 12 fault scenarios
python run_scenario.py crash-cart      # break, collect evidence, fix (about 3 minutes)
streamlit run app.py                   # open the dashboard and investigate the saved run
python run_scenario.py --all           # all 12 scenarios (about 40 minutes)
python evaluate.py                     # RootCite vs baseline, writes runs/results.csv
python run_scenario.py --reset         # restore every service if anything is left broken
```

For a live demo: `python run_scenario.py crash-cart --keep`, then in the dashboard choose **Live: collect now**.

## Scenarios

12 faults across 4 types, each with a known cause in `scenarios/*.yaml`:

| Type | Targets | How |
| --- | --- | --- |
| crash | cartservice, paymentservice, currencyservice | scale to 0 replicas |
| bad_config | checkoutservice, frontend, recommendationservice | wrong service port in an `*_ADDR` variable |
| resource_exhaustion | recommendationservice, adservice, emailservice | 20Mi memory limit → OOMKilled |
| latency | productcatalogservice, currencyservice, cartservice | Chaos Mesh 2000 ms network delay |

## Tests

```powershell
python -m pytest -q     # 27 tests, no cluster or API key needed
```

## Limitations

- Small local cluster, synthetic traffic from Online Boutique's load generator, and a fixed set of fault types.
- Evidence is a 10-minute snapshot; no traces yet.
- Cost figures use paid-tier list prices; on the free tier the real cost is zero.

## Safety

- API key only in `.env` (git-ignored). Logs are redacted before they reach Gemini.
- Only allow-listed kubectl commands can run, after a dry run and explicit approval.
- The dashboard only listens on this PC (`.streamlit/config.toml`), so nobody on the same network can open it.
