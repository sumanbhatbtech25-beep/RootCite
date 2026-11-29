# RootCite

**Evidence-cited incident investigation with Gemini.** RootCite finds why a microservices app broke, cites the exact log line, event, config value or metric behind every claim, checks those citations in code, and changes nothing without a human's approval.

Built for CODERED'26 · Track 1 (Niveus Solutions) · PS 02: AI Incident Investigation for Cloud-Native Systems.
Team RootCite: Suman Bhat (lead), Ayush Sharma, Mohit Soni.

## The problem

**User:** the on-call engineer (SRE or platform engineer) who gets paged for a microservices shop.
**Bottleneck:** getting from an alert to a root cause they can trust. The alert usually fires on a symptom: the frontend returns errors, while the broken service is one or two calls away. Logs from a dozen services, events and config have to be read side by side, and every service that calls the broken one looks guilty.
**Outcome we measure:** whether the top-ranked cause is the right service and fault type, whether its evidence checks out, and the time, tokens and cost to get there, against a plain-prompt baseline.

Grounding in public SRE material:

- Google's SRE book separates *symptoms* (what is broken) from *causes* (why), and asks for alerts on symptoms. That is exactly why the alert rarely names the broken service: [Monitoring Distributed Systems](https://sre.google/sre-book/monitoring-distributed-systems/).
- It describes troubleshooting as forming hypotheses and testing them against evidence, and warns against confusing correlation with causation. RootCite separates *confirmed* from *hypothesis* and makes every claim point at evidence: [Effective Troubleshooting](https://sre.google/sre-book/effective-troubleshooting/).
- It treats incident handling and blameless postmortems as structured work, which RootCite's review step and evidence-linked postmortem follow: [Managing Incidents](https://sre.google/sre-book/managing-incidents/), [Postmortem Culture](https://sre.google/sre-book/postmortem-culture/).

**Representative scenario:** in `crash-cart`, the alert says "Frontend 5xx errors rising". The frontend logs are full of errors, but the fault is that `cartservice` has 0 replicas. A tool that reads only the loudest logs blames the frontend.

## Why not just paste logs into a chatbot?

| | Plain chatbot | RootCite |
| --- | --- | --- |
| Input | Raw logs, as many as fit | A small, numbered evidence pack: logs, events, config, memory limits, metrics |
| Answer | Free text | Up to 3 ranked causes in a fixed JSON schema |
| Proof | None | Every claim cites evidence IDs; code checks each ID exists and that a cause cites evidence from its own service |
| Changes to the cluster | You copy-paste a command | Allow-listed kubectl only, dry run first, runs only after you approve |
| Measured | No | `evaluate.py` scores both on the same faults and lists every miss |

## A real run

`python run_scenario.py crash-cart` scaled `cartservice` to 0 replicas, waited 2 minutes and collected the evidence pack.
These lines are from that pack, exactly as Gemini saw them:

```text
ALERT: Frontend 5xx errors rising; users report the cart page fails
[D-cartservice] (deployment, cartservice) deployment cartservice desired=0 ready=0 available=0
[E-001] (event, cartservice) Normal Killing Pod/cartservice-574c7f4cdd-qvzp6: Stopping container server
[L-frontend-001] (log, frontend) [error] request error | error: could not retrieve cart: ... dial tcp <ip>:7070: connect: connection refused
```

Gemini's answer after the verifier:

- **#1 cause:** `cartservice` · crash · confidence 100% · ✅ evidence verified
- "The cartservice deployment shows desired=0 and ready=0." → `D-cartservice` ✅
- "Kubernetes events show cartservice pod being killed and scaled down to 0." → `E-001` `E-002` `E-003` ✅
- Symptom, not cause: "Frontend gets connection refused dialing cartservice on port 7070." → `L-frontend-001..003` ✅
- Proposed fix (needs approval): `kubectl scale deployment/cartservice --replicas=1`

Top cause correct · 3 of 3 claims verified · diagnosis in under 6 seconds.

## How it works

```mermaid
flowchart LR
    A[Fault injected<br/>run_scenario.py] --> B[Collect evidence<br/>collector.py]
    B --> C[Diagnose<br/>Gemini, diagnose.py]
    C --> D[Verify citations<br/>verify.py]
    D --> E[Engineer review<br/>app.py]
    E --> F[Dry run + approve<br/>actions.py]
    E --> G[Postmortem<br/>Gemini]
    B --> H[Evaluate vs baseline<br/>evaluate.py]
```

1. **Alert:** a fault is injected into [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) (Google's 11-service demo shop) on a local kind cluster.
2. **Collect** (`rootcite/collector.py`): deployments, pods, events, `*_ADDR` config, memory limits, metrics and error logs. Logs are filtered, de-duplicated and redacted (IPs, emails, tokens). Missing data is listed, never hidden.
3. **Diagnose** (`rootcite/diagnose.py`): Gemini returns up to 3 ranked causes. Every claim must cite evidence IDs.
4. **Verify** (`rootcite/verify.py`): every cited ID is checked against the pack. A cause with no valid evidence about its own service is marked unverified and moved down.
5. **Review** (`app.py`): the engineer confirms, corrects or rejects the diagnosis.
6. **Approve** (`rootcite/actions.py`): the proposed fix must pass the allow-list, can be dry-run, and only runs after explicit approval.
7. **Postmortem:** evidence-linked Markdown, with a count of how many sentences cite valid evidence.
8. **Evaluate** (`evaluate.py`): RootCite vs the baseline on the same saved runs.

### Evidence IDs

| Prefix | What it is | Example |
| --- | --- | --- |
| `D-` | Deployment replicas | `D-cartservice` |
| `C-` | Config: service addresses and memory limits | `C-checkoutservice-PAYMENT_SERVICE_ADDR` |
| `P-` | Pod status, restarts, OOMKilled, CrashLoopBackOff | `P-recommendationservice-6c7d8e9f0a-xyz12` |
| `E-` | Kubernetes events (last 15 min) | `E-004` |
| `M-` | CPU and memory from `kubectl top` | `M-frontend-54b9f9678-rtbwl` |
| `L-` | Error logs, grouped with a repeat count | `L-frontend-003` |
| `LP-` | Logs from a container's previous crash | `LP-adservice-001` |

### Where Gemini is used

| Feature | Model | File |
| --- | --- | --- |
| Root-cause diagnosis (structured JSON) | `gemini-3.5-flash` | `rootcite/diagnose.py` → `diagnose()` |
| Baseline for comparison | `gemini-3.5-flash` | `rootcite/diagnose.py` → `baseline()` |
| Postmortem draft | `gemini-3.1-flash-lite` | `rootcite/diagnose.py` → `postmortem()` |

- Models and the thinking level (`low` by default) are set in `rootcite/config.py` or `.env`.
- Each request has a 60 s time limit. HTTP 429/5xx and network errors are retried at most 3 times with backoff. After that the dashboard shows a clear "Gemini unavailable" state and changes nothing.

## Setup on Windows

Needs: Docker Desktop (running), kind, kubectl, Python 3.10+, and Helm (only for latency faults).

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
python check_setup.py                                            # every line should say OK
```

Get a free API key at [Google AI Studio](https://aistudio.google.com/apikey).

## Use it

```powershell
python run_scenario.py --list          # the 12 fault scenarios
python run_scenario.py crash-cart      # break, collect evidence, fix (about 3 minutes)
streamlit run app.py                   # dashboard at http://localhost:8501
python run_scenario.py --all           # all 12 scenarios (about 40 minutes)
python evaluate.py                     # RootCite vs baseline, writes runs/results.csv
python run_scenario.py --reset         # restore every service if anything is left broken
```

In the dashboard, pick the saved run and click **Investigate with Gemini**.

**Live demo:** run `python run_scenario.py crash-cart --keep` (the fault stays in place), choose **Live: collect now** in the dashboard, investigate, then approve the proposed fix or run `--reset`.

## Scenarios

12 faults across 4 types. Each one's true cause is written in `scenarios/*.yaml`, which is the answer key for scoring.

| Type | Targets | How |
| --- | --- | --- |
| crash | cartservice, paymentservice, currencyservice | scale to 0 replicas |
| bad_config | checkoutservice, frontend, recommendationservice | wrong port in a `*_ADDR` variable |
| resource_exhaustion | recommendationservice, adservice, emailservice | 20Mi memory limit → OOMKilled |
| latency | productcatalogservice, currencyservice, cartservice | Chaos Mesh 2000 ms network delay |

## Evaluation

`python evaluate.py` runs both methods on every saved scenario run:

- **RootCite:** the evidence pack, citation rules and the verifier.
- **Baseline:** one plain Gemini prompt ("What is the root cause?") with up to 60,000 characters of raw logs. Every service gets an equal share, so one noisy service cannot push out the others.

It reports top-1 and top-3 service accuracy, cause-type accuracy, time to diagnosis, tokens, cost per incident and context size. It prints every run with its prediction, so every miss is visible. A failed API call counts as a miss.

**Limits of the baseline we chose:** it has no evidence IDs, so nobody can check what its answer rests on. It has no verifier, so a wrong guess looks as confident as a right one. It has to fit raw logs from 12 services into 60,000 characters, so the broken service's few lines can be cut while healthy services fill the space. It also sees no deployment state, events, config or memory limits, so it cannot see faults that leave little trace in logs, like a service scaled to 0.

### Results so far

Two scenarios scored on 29 Nov 2026 with `gemini-3.5-flash` at thinking level `low`, both methods on the same evidence window:

| Scenario | Method | Predicted | Correct (service · type) | Top cause verified | Time | Tokens in / out | Context | Est. cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| crash-cart | RootCite | cartservice · crash | ✓ · ✓ | ✓ | 3.1 s | 4,815 / 417 | 12.2k chars | $0.011 |
| crash-cart | Baseline | cartservice · crash | ✓ · ✓ | n/a | 7.4 s | 18,970 / 274 | 45.8k chars | $0.031 |
| config-checkout-payment | RootCite | checkoutservice · bad_config | ✓ · ✓ | ✓ | 64.8 s* | 5,419 / 375 | 13.6k chars | $0.012 |
| config-checkout-payment | Baseline | checkoutservice · bad_config | ✓ · ✓ | n/a | 3.7 s | 20,352 / 482 | 47.4k chars | $0.035 |

\* One HTTP 504 from Gemini after 60 s, then a successful retry that took about 3 s.

On these two faults both methods find the right service. RootCite does it with about 4× fewer input tokens and a third of the cost, and its answer comes with checked evidence. Two scenarios are not enough to compare accuracy; the full 12-scenario run is the next step. Costs use paid-tier list prices; on the free tier the real cost is $0.

## Safety

- The API key lives only in `.env` (git-ignored). Logs are redacted before they reach Gemini.
- A fix command must use one of `rollout undo/restart`, `scale` or `set resources/env`, on exactly one `deployment/<name>`, with only the flags `--replicas`, `--limits`, `--requests` or `--to-revision`. Everything else is blocked, including delete, exec, `--all`, `--context` and label selectors.
- Nothing runs without a dry run option and an explicit approval click. Approvals and blocks are logged to `runs/actions.jsonl`.
- The dashboard only listens on this PC (`.streamlit/config.toml`), so nobody on the same network can open it.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `check_setup.py` says kubectl cannot reach the cluster | Start Docker Desktop, then `kubectl config use-context kind-rootcite` |
| "Gemini unavailable" or HTTP 429 | Free-tier rate limit. Wait a minute and try again |
| A service stays broken after a run | `python run_scenario.py --reset` |
| Latency scenarios do nothing | Chaos Mesh needs Helm. Install it and run `setup_cluster.ps1` again |
| Dashboard shows old behaviour after a code change | Stop Streamlit (Ctrl+C) and run `streamlit run app.py` again |

## Project layout

```text
app.py              Streamlit dashboard
run_scenario.py     inject a fault, collect evidence, undo
evaluate.py         RootCite vs baseline -> runs/results.csv
check_setup.py      checks cluster, metrics, Chaos Mesh and Gemini
rootcite/           collector, diagnose, verify, actions, faults, kube, store, config
scenarios/          the 12 faults and their known causes
tests/              python -m pytest -q  (32 tests, no cluster or API key needed)
runs/               saved evidence packs and results (git-ignored)
```

## Data provenance

All telemetry is generated by the team on its own laptop. It comes from [Online Boutique](https://github.com/GoogleCloudPlatform/microservices-demo) v0.10.7 (Apache 2.0) running on a local kind cluster, with synthetic traffic from the app's own load generator. Faults are injected by `run_scenario.py` from `scenarios/*.yaml`, and latency uses [Chaos Mesh](https://chaos-mesh.org) 2.8.9. No employer, client or production data is used. Logs are redacted (IPs, emails, tokens) before they reach Gemini. Free-tier Gemini requests may be used by Google, so nothing confidential is sent.

## Scope, limitations and known failures

- **Coverage:** 12 scenarios across 4 fault types are scripted. 2 are scored so far (crash and bad_config). The OOM and latency scenarios have not yet been run end to end.
- **Environment:** a small local cluster with synthetic traffic and one replica per service. This is a test of the method, not a claim of production readiness. Diagnoses stay hypotheses until an engineer confirms them.
- **Telemetry:** a 10-minute snapshot of deployments, pods, events, config, metrics and error logs. There are no traces yet.
- **Verifier:** a cause counts as verified only if it cites evidence from its own service. A real cause backed only by its callers' timeout logs, as can happen with latency, will show as unverified.
- **Access:** evidence collection and approved fixes use the engineer's own kubectl login. A read-only service account for collection is planned.
- **Known failures seen:** a Gemini HTTP 504 after 60 s (retried), and missing logs for a service with 0 pods (shown as a data gap, not hidden).
- **Cost:** figures are estimates at paid-tier list prices.

## License

MIT, see [LICENSE](LICENSE).
