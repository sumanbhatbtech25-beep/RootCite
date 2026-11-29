"""RootCite dashboard.  Run:  streamlit run app.py

One incident, four steps: Diagnose -> Review -> Fix -> Postmortem.
"""
import csv
import json
from typing import get_args

import streamlit as st

from rootcite import actions, config, store
from rootcite.collector import collect, render_pack
from rootcite.diagnose import CauseType, GeminiUnavailable, diagnose, postmortem
from rootcite.kube import KubeError

st.set_page_config(page_title="RootCite", page_icon=":material/troubleshoot:", layout="wide")
st.markdown("""<style>
/* White on amber is about 2:1; dark text on amber reads at about 9:1. */
[data-testid^="stBaseButton-primary"]:not(:disabled), [data-testid^="stBaseButton-primary"]:not(:disabled) * { color: #141415 !important; }
.stApp { font-variant-numeric: tabular-nums; }
</style>""", unsafe_allow_html=True)

CAUSE_TYPES = list(get_args(CauseType))   # one list, defined in diagnose.py
STEPS = {"diagnose": "Diagnose", "review": "Review", "fix": "Fix", "postmortem": "Postmortem"}
ORDER = list(STEPS)
RISK_COLOR = {"low": "green", "medium": "orange", "high": "red"}


VIEWS = [":material/search: Investigation", ":material/folder_open: All reports",
         ":material/list_alt: Evidence pack", ":material/leaderboard: Evaluation results"]


def go(step):
    st.session_state.step = step


def read_log(name):
    """Rows of runs/<name>.jsonl (the review and fix-decision logs)."""
    p = config.RUNS_DIR / f"{name}.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def open_report(rows):
    """Row picked in All reports: open that incident at step 1."""
    picked = st.session_state.reports_table.selection.rows
    if picked:
        st.session_state.mode = "Saved run"
        st.session_state.run_pick = rows[picked[0]]["run_id"]
        st.session_state.view = VIEWS[0]
        go("diagnose")


def run_label(run_id):
    """20261129-201820-crash-cart -> crash-cart · 29/11 20:18"""
    parts = run_id.split("-", 2)
    if len(parts) < 3 or len(parts[0]) != 8 or len(parts[1]) != 6:
        return run_id
    d, t, name = parts
    return f"{name} · {d[6:8]}/{d[4:6]} {t[:2]}:{t[2:4]}"


def show_evidence(ids, idx):
    """The cited evidence as one printout block: ID, then the exact line from the pack."""
    lines = []
    for i in ids:
        it = idx.get(i)
        if it:
            rep = f"  (seen {it['count']}x)" if it.get("count", 1) > 1 else ""
            lines.append(f"{i:<16} {it['text']}{rep}")
        else:
            lines.append(f"{i:<16} not in the evidence pack, rejected by the verifier")
    if lines:
        st.code("\n".join(lines), language=None, wrap_lines=True)


def render_cause(cause, idx, top):
    """A cause with its claims, each followed by the exact evidence lines it cites."""
    state = ":green-badge[Confirmed]" if cause["status"] == "confirmed" else ":orange-badge[Hypothesis]"
    ver = (":green-badge[:material/verified: Evidence verified]" if cause["evidence_ok"]
           else ":red-badge[:material/gpp_maybe: Unverified]")
    if top:
        st.caption("Most likely root cause")
    st.markdown(f"{'##' if top else '####'} {cause['service']} · {cause['cause_type'].replace('_', ' ')}")
    st.markdown(f"{state} {ver}")
    st.progress(min(max(cause["confidence"], 0.0), 1.0), text=f"Confidence {cause['confidence']:.0%}")
    st.write(cause["summary"])
    if cause.get("verifier_note"):
        st.caption(cause["verifier_note"])
    for cl in cause["claims"]:
        mark = ":green[:material/check_circle:]" if cl["supported"] else ":red[:material/cancel:]"
        st.markdown(f"{mark} {cl['text']}")
        if top:
            show_evidence(cl["evidence_ids"], idx)
        else:
            st.markdown(" ".join(f"`{i}`" for i in cl["evidence_ids"]))


def needs(step, message):
    """Shown when a step is opened too early: say what to do and offer the button to do it."""
    st.info(message, icon=":material/info:")
    st.button(f"Go to {STEPS[step]}", icon=":material/arrow_back:", on_click=go, args=(step,))


def nav_buttons(step):
    """Back / Next under every step, so the whole flow is one click at a time."""
    i = ORDER.index(step)
    st.divider()
    left, _, right = st.columns([1, 2, 1])
    if i > 0:
        prev = ORDER[i - 1]
        left.button(f"Back: {STEPS[prev]}", icon=":material/arrow_back:", on_click=go, args=(prev,),
                    width="stretch", key=f"back-{step}")
    if i < len(ORDER) - 1:
        nxt = ORDER[i + 1]
        right.button(f"Next: {STEPS[nxt]}", icon=":material/arrow_forward:", icon_position="right",
                     type="primary", on_click=go, args=(nxt,), width="stretch", key=f"next-{step}")


# ---------------- sidebar ----------------
with st.sidebar:
    st.markdown("## :material/troubleshoot: RootCite")
    st.caption("Evidence-cited incident investigation with Gemini")

    view = st.radio("View", VIEWS, key="view", label_visibility="collapsed")
    st.divider()

    mode = st.radio("Incident source", ["Saved run", "Live: collect now"], horizontal=True, key="mode",
                    on_change=go, args=("diagnose",))
    if mode == "Saved run":
        runs = store.list_runs()
        if not runs:
            st.info("No saved runs yet. Run `python run_scenario.py crash-cart` or use Live.")
        else:
            st.selectbox("Incident", runs, format_func=run_label, key="run_pick", on_change=go, args=("diagnose",))
            st.session_state.run_id = st.session_state.run_pick
    else:
        alert = st.text_area("What is the alert?", "Checkout failures rising; orders are not completing")
        if st.button("Collect evidence now", type="primary", icon=":material/download:", width="stretch"):
            with st.spinner("Reading pods, events, config, metrics and logs..."):
                try:
                    pack = collect(alert)
                    run_id = store.new_run_id("live")
                    store.save(run_id, "pack", pack)
                    st.session_state.run_id = run_id
                    go("diagnose")
                except KubeError as e:
                    st.error(f"Cluster problem: {e}")

    st.divider()
    st.caption(f"Diagnosis: `{config.DIAGNOSIS_MODEL}`  \nPostmortem: `{config.SUMMARY_MODEL}`")
    if config.GEMINI_API_KEY:
        st.badge("API key set", icon=":material/check:", color="green")
    else:
        st.badge("API key missing: add it to .env", icon=":material/error:", color="red")


# ---------------- all reports (no incident needed) ----------------
if view.endswith("All reports"):
    st.title("All reports")
    st.caption("Every saved incident and what was done with it. Select a row to open it.")
    decisions = read_log("actions")
    rows = []
    for rid in store.list_runs():
        pk, sc, rc = store.load(rid, "pack"), store.load(rid, "scenario"), store.load(rid, "rootcite")
        bl, rv = store.load(rid, "baseline"), store.load(rid, "review")
        top = rc["diagnosis"]["causes"][0] if rc and rc["diagnosis"]["causes"] else None
        fixes = [a["decision"] for a in decisions if a.get("run") == rid]
        rows.append({
            "Incident": run_label(rid),
            "Alert": pk["alert"],
            "Answer key": f"{sc['known_cause']['service']} · {sc['known_cause']['cause_type']}" if sc else "live",
            "RootCite": f"{top['service']} · {top['cause_type']}" if top else "no cause found" if rc else "not diagnosed",
            "Verified": rc["diagnosis"]["verifier"]["top_cause_verified"] if rc else None,
            "Baseline": f"{bl['answer']['service']} · {bl['answer']['cause_type']}" if bl else "",
            "Review": rv["decision"] if rv else "",
            "Fix": fixes[-1] if fixes else "",
            "Postmortem": bool(store.load(rid, "postmortem")),
            "run_id": rid,
        })
    if not rows:
        st.info("No saved runs yet. Run `python run_scenario.py crash-cart`.", icon=":material/info:")
    else:
        st.dataframe(rows, key="reports_table", on_select=lambda: open_report(rows), selection_mode="single-row",
                     hide_index=True, width="stretch", column_config={"run_id": None})
    reviews = read_log("reviews")
    with st.expander(f"Review log ({len(reviews)})", icon=":material/rate_review:"):
        st.dataframe(reviews, hide_index=True, width="stretch") if reviews else st.caption("No reviews saved yet")
    with st.expander(f"Fix decisions log ({len(decisions)})", icon=":material/gavel:"):
        st.dataframe(decisions, hide_index=True, width="stretch") if decisions else st.caption("No fixes approved or blocked yet")
    st.stop()


# ---------------- evaluation results (no incident needed) ----------------
if view.endswith("Evaluation results"):
    st.title("Evaluation results")
    st.caption("RootCite vs a plain Gemini prompt on the same faults. Every miss is listed.")
    p = config.RUNS_DIR / "results.csv"
    if not p.exists():
        st.info("No results yet. Run `python run_scenario.py --all`, then `python evaluate.py`.",
                icon=":material/info:")
    else:
        with open(p, encoding="utf-8") as f:
            data = list(csv.DictReader(f))
        cols = st.columns(2)
        for col, method in zip(cols, ("rootcite", "baseline")):
            r = [x for x in data if x["method"] == method]
            if r:
                n = len(r)
                with col.container(border=True):
                    st.subheader("RootCite" if method == "rootcite" else "Baseline")
                    a, b, c = st.columns(3)
                    a.metric("Top-1 accuracy", f"{sum(x['top1_service'] == 'True' for x in r) / n:.0%}")
                    b.metric("Top-3 accuracy", f"{sum(x['top3_service'] == 'True' for x in r) / n:.0%}")
                    ok = [x for x in r if not x["error"]]   # failed calls are saved as 0 s; leave them out of time
                    c.metric("Avg time", f"{sum(float(x['seconds']) for x in ok) / len(ok):.1f} s" if ok else "n/a")
                    if len(ok) < n:
                        st.caption(f"{n - len(ok)} failed call{'s' if n - len(ok) > 1 else ''}, counted as misses")
        st.dataframe(data, width="stretch", hide_index=True)
    st.stop()


run_id = st.session_state.get("run_id")
if not run_id:
    st.title("RootCite")
    st.markdown("Pick an incident in the sidebar, or collect live evidence. Then follow four steps:")
    for n, (step, text) in enumerate([
            ("Diagnose", "Gemini ranks the likely causes; every claim cites evidence and is checked."),
            ("Review", "You confirm, correct or reject the diagnosis."),
            ("Fix", "A safe kubectl fix: dry run first, nothing runs without your approval."),
            ("Postmortem", "An evidence-linked write-up you can download.")], start=1):
        st.markdown(f"**{n}. {step}**: {text}")
    st.stop()

pack = store.load(run_id, "pack")
scen = store.load(run_id, "scenario")
idx = {it["id"]: it for it in pack["items"]}
result = store.load(run_id, "rootcite")
review = store.load(run_id, "review")
pm = store.load(run_id, "postmortem")

# ---------------- evidence pack view ----------------
if view.endswith("Evidence pack"):
    st.title("Evidence pack")
    st.caption(f"{run_label(run_id)} · {pack['stats']['items']} items · window {pack['window']}")
    q = st.text_input("Filter", placeholder="Service, evidence ID or text, e.g. cartservice or E-001")
    rows = [it for it in pack["items"] if not q or q.lower() in json.dumps(it).lower()]
    st.dataframe([{k: it.get(k) for k in ("id", "kind", "service", "count", "text")} for it in rows],
                 width="stretch", hide_index=True)
    with st.expander("Exact text sent to Gemini", icon=":material/code:"):
        st.code(render_pack(pack), language="text")
    raw_path = config.RUNS_DIR / run_id / "raw_logs.txt"
    if raw_path.exists():
        raw = raw_path.read_text(encoding="utf-8")
        with st.expander(f"Raw logs given to the baseline ({len(raw) / 1000:.1f}k chars)", icon=":material/article:"):
            st.code(raw, language=None)
    st.stop()

# ---------------- investigation: header ----------------
status = (":green-badge[Postmortem ready]" if pm else ":green-badge[Reviewed]" if review
          else ":blue-badge[Diagnosed]" if result else ":gray-badge[Not diagnosed yet]")
st.caption(f"Incident · {run_label(run_id)}")
st.title(pack["alert"])
gaps = len(pack.get("missing_data", []))
st.markdown(f"{status} &nbsp; `{pack['stats']['items']} evidence items` `{pack['stats']['chars'] / 1000:.1f}k chars` "
            f"`last {pack['window']}`")
if gaps:
    with st.expander(f"{gaps} source{'s' if gaps > 1 else ''} RootCite could not read", icon=":material/warning:"):
        for m in pack["missing_data"]:
            st.caption(m)

done = {"diagnose": bool(result), "review": bool(review), "fix": False, "postmortem": bool(pm)}
st.session_state.setdefault("step", "diagnose")
step = st.segmented_control(
    "Step", ORDER, required=True, key="step", width="stretch", label_visibility="collapsed",
    format_func=lambda s: f"{ORDER.index(s) + 1}. {STEPS[s]}" + ("  ✓" if done[s] else ""))

# ---------------- step 1: diagnose ----------------
if step == "diagnose":
    if not result:
        st.markdown("Send the evidence pack to Gemini. It returns up to 3 ranked causes, "
                    "and RootCite checks every evidence ID it cites.")
    if st.button("Investigate with Gemini" if not result else "Investigate again", icon=":material/search:",
                 type="primary" if not result else "secondary"):
        with st.status("Investigating...", expanded=True) as s:
            st.write("Sending the evidence pack to Gemini with the citation rules...")
            try:
                result = diagnose(pack)
                st.write("Checking every cited evidence ID...")
                store.save(run_id, "rootcite", result)
                s.update(label="Investigation complete", state="complete", expanded=False)
            except GeminiUnavailable as e:
                s.update(label="Gemini unavailable", state="error")
                st.error(f"{e}\n\nNothing was changed. Try again in a minute, or check your API key and limits.")
            except Exception as e:
                s.update(label="Investigation failed", state="error")
                st.error(f"Unexpected error: {e}")

    if result:
        d, u = result["diagnosis"], result["usage"]
        v = d["verifier"]
        st.caption(f"{v['claims_supported']} of {v['claims_total']} claims verified · {u['seconds']:.1f} s · "
                   f"{u['input_tokens'] / 1000:.1f}k in / {u['output_tokens']} out tokens · "
                   f"${u['cost_usd']:.3f} at paid-tier prices")
        if d.get("not_enough_evidence"):
            st.warning("Gemini says there is not enough evidence for a confident diagnosis",
                       icon=":material/warning:")

        causes = d["causes"]
        if causes:
            with st.container(border=True):   # the verdict: the one bright card on the screen
                render_cause(causes[0], idx, top=True)
        if len(causes) > 1:
            with st.expander(f"Other candidates ({len(causes) - 1})", icon=":material/format_list_numbered:"):
                for rank, cause in enumerate(causes[1:], start=2):
                    st.markdown(f"**{rank}.**")
                    render_cause(cause, idx, top=False)
        if d.get("symptoms"):
            with st.expander(f"Symptoms seen in other services ({len(d['symptoms'])})", icon=":material/sensors:"):
                for sy in d["symptoms"]:
                    st.markdown(f"- {sy['text']} " + " ".join(f"`{i}`" for i in sy["evidence_ids"]))
        if d.get("missing_data"):
            st.info("Gemini would like more data: " + "; ".join(d["missing_data"]), icon=":material/info:")
        if scen:
            kc = scen["known_cause"]
            hit = d["causes"] and d["causes"][0]["service"] == kc["service"]
            st.caption(f"Test scenario answer key: `{kc['service']}` · {kc['cause_type']} → "
                       + ("top-1 correct" if hit else "top-1 miss"))
        bl = store.load(run_id, "baseline")
        if bl:
            with st.expander(f"Baseline answer: {bl['answer']['service']} · {bl['answer']['cause_type']}",
                             icon=":material/compare_arrows:"):
                st.caption("One plain Gemini prompt with the raw logs, no evidence IDs and no verifier")
                st.write(bl["answer"]["explanation"])
        nav_buttons("diagnose")

# ---------------- step 2: review ----------------
elif step == "review":
    if not result:
        needs("diagnose", "Run the diagnosis first. You review Gemini's answer here.")
    else:
        d = result["diagnosis"]
        top = d["causes"][0] if d["causes"] else None
        if top:
            st.markdown(f"Gemini's top cause: **`{top['service']}` · {top['cause_type']}** "
                        f"({top['confidence']:.0%} confidence)")
        with st.form("review", border=True):
            choice = st.radio("Your decision", ["Confirm", "Correct", "Reject"], horizontal=True)
            c1, c2 = st.columns(2)
            svc = c1.text_input("Service (change it if correcting)", top["service"] if top else "")
            ctype = c2.selectbox("Cause type (change it if correcting)", CAUSE_TYPES,
                                 index=CAUSE_TYPES.index(top["cause_type"]) if top and top["cause_type"] in CAUSE_TYPES else 0)
            note = st.text_area("Note (optional)")
            if st.form_submit_button("Save review", type="primary", icon=":material/save:"):
                review = {"decision": choice, "service": svc, "cause_type": ctype, "note": note}
                store.save(run_id, "review", review)
                store.append_log("reviews", {"run": run_id, **review})
                st.success("Review saved · next, check the proposed fix", icon=":material/check:")
        if review:
            st.caption(f"Saved review: {review['decision']} · {review.get('service')} · "
                       f"{review.get('cause_type')} {('· ' + review['note']) if review.get('note') else ''}")
        nav_buttons("review")

# ---------------- step 3: fix ----------------
elif step == "fix":
    if not result:
        needs("diagnose", "Run the diagnosis first. It proposes the fix you approve here.")
    else:
        act = result["diagnosis"].get("proposed_action")
        if not act:
            st.info("Gemini proposed no action for this incident", icon=":material/info:")
        else:
            ok, reason, _ = actions.check(act["command"])
            with st.container(border=True):
                st.markdown(f"{act['description']}  \n:{RISK_COLOR.get(act['risk'], 'gray')}-badge[Risk: {act['risk']}]")
                st.code(f"kubectl {act['command'].removeprefix('kubectl ').strip()}", language="bash")
                (st.success if ok else st.error)(f"Safety check: {reason}",
                                                  icon=":material/shield:" if ok else ":material/block:")
            dry_key = f"dry-{run_id}-{act['command']}"   # a new proposal needs its own dry run
            st.markdown("**1. Dry run** shows what would change, without changing anything.")
            if st.button("Dry run", icon=":material/visibility:", disabled=not ok):
                try:
                    st.session_state[dry_key] = actions.dry_run(act["command"]) or "(no output)"
                except KubeError as e:
                    st.error(str(e))
            if dry_key in st.session_state:
                st.code(st.session_state[dry_key], language="text")
            st.markdown("**2. Approve or block**")
            approved = st.checkbox("I have read the dry run and approve this change",
                                   disabled=not ok or dry_key not in st.session_state)
            b1, b2, _ = st.columns([1, 1, 2])
            if b1.button("Approve and run", type="primary", icon=":material/play_arrow:",
                         disabled=not (ok and approved), width="stretch"):
                try:
                    out = actions.execute(act["command"])
                    store.append_log("actions", {"run": run_id, "command": act["command"], "decision": "approved"})
                    st.success(out or "Done", icon=":material/check:")
                except KubeError as e:
                    st.error(str(e))
            if b2.button("Block", icon=":material/block:", width="stretch"):
                store.append_log("actions", {"run": run_id, "command": act["command"], "decision": "blocked"})
                st.info("Blocked · nothing was changed", icon=":material/info:")
        history = [a for a in read_log("actions") if a.get("run") == run_id]
        if history:
            st.caption("Decisions for this incident: "
                       + " · ".join(f"{a['decision']} `{a['command']}`" for a in history))
        nav_buttons("fix")

# ---------------- step 4: postmortem ----------------
else:
    if not result:
        needs("diagnose", "Run the diagnosis first.")
    elif review is None:
        needs("review", "Save your review first. The postmortem is written from it.")
    else:
        if st.button("Generate postmortem" if not pm else "Write it again", icon=":material/description:",
                     type="primary" if not pm else "secondary"):
            try:
                with st.spinner("Writing the postmortem..."):
                    pm = postmortem(result["diagnosis"], review, pack)
                    store.save(run_id, "postmortem", pm)
            except GeminiUnavailable as e:
                st.error(str(e))
        if pm:
            chk = pm["check"]
            st.caption(f"{chk['with_citation']} of {chk['sentences']} sentences cite evidence · "
                       f"{chk['invalid_ids']} invalid IDs")
            st.download_button("Download postmortem.md", pm["markdown"], file_name=f"postmortem-{run_id}.md",
                               icon=":material/download:")
            with st.container(border=True):
                st.markdown(pm["markdown"])
        nav_buttons("postmortem")
