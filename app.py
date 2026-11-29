"""RootCite dashboard.  Run:  streamlit run app.py"""
import csv
import json

import streamlit as st

from rootcite import actions, config, store
from rootcite.collector import collect, render_pack
from rootcite.diagnose import GeminiUnavailable, diagnose, postmortem
from rootcite.kube import KubeError

st.set_page_config(page_title="RootCite", page_icon="🔎", layout="wide")

CAUSE_TYPES = ["crash", "bad_config", "resource_exhaustion", "latency", "dependency_failure", "unknown"]


def evidence_index(pack):
    return {it["id"]: it for it in pack["items"]}


def show_evidence(ids, idx):
    for i in ids:
        it = idx.get(i)
        if it:
            rep = f" ×{it['count']}" if it.get("count", 1) > 1 else ""
            st.markdown(f"`{i}` · *{it['kind']}, {it['service']}*{rep}  \n{it['text']}")
        else:
            st.markdown(f"`{i}` ❌ **not in the evidence pack** (rejected by verifier)")


# ---------------- sidebar ----------------
st.sidebar.title("🔎 RootCite")
st.sidebar.caption("Evidence-cited incident investigation with Gemini")
mode = st.sidebar.radio("Investigation source", ["Saved run", "Live: collect now"])

if mode == "Saved run":
    runs = store.list_runs()
    if not runs:
        st.sidebar.info("No saved runs yet. Use Live mode or `python run_scenario.py crash-cart`.")
    else:
        st.session_state.run_id = st.sidebar.selectbox("Run", runs)
else:
    alert = st.sidebar.text_area("Alert", "Checkout failures rising; orders are not completing")
    if st.sidebar.button("Collect evidence from the cluster", type="primary"):
        with st.spinner("Reading pods, events, config, metrics and logs..."):
            try:
                pack = collect(alert)
                run_id = store.new_run_id("live")
                store.save(run_id, "pack", pack)
                st.session_state.run_id = run_id
            except KubeError as e:
                st.sidebar.error(f"Cluster problem: {e}")

st.sidebar.divider()
st.sidebar.markdown(f"**Diagnosis model:** `{config.DIAGNOSIS_MODEL}`  \n**Summary model:** `{config.SUMMARY_MODEL}`")
st.sidebar.markdown("**API key:** " + ("✅ set" if config.GEMINI_API_KEY else "❌ missing (add it to `.env`)"))

run_id = st.session_state.get("run_id")
tab_inv, tab_ev, tab_res = st.tabs(["Investigation", "Evidence pack", "Evaluation results"])

if not run_id:
    with tab_inv:
        st.title("RootCite")
        st.write("Pick a saved run or collect live evidence from the sidebar to start.")
else:
    pack = store.load(run_id, "pack")
    scen = store.load(run_id, "scenario")
    idx = evidence_index(pack)

    with tab_inv:
        st.title("Incident investigation")
        c1, c2, c3 = st.columns(3)
        c1.metric("Evidence items", pack["stats"]["items"])
        c2.metric("Context size", f"{pack['stats']['chars']:,} chars")
        c3.metric("Window", pack["window"])
        st.markdown(f"**Alert:** {pack['alert']}")
        for m in pack.get("missing_data", []):
            st.warning(f"Missing data: {m}")

        # ---- 1. diagnose ----
        result = store.load(run_id, "rootcite")
        if st.button("🔍 Investigate with Gemini", type="primary"):
            with st.status("Investigating...", expanded=True) as s:
                st.write("Sending the evidence pack to Gemini with the citation rules...")
                try:
                    result = diagnose(pack)
                    st.write("Checking every cited evidence ID...")
                    store.save(run_id, "rootcite", result)
                    s.update(label="Investigation complete", state="complete")
                except GeminiUnavailable as e:
                    s.update(label="Gemini unavailable", state="error")
                    st.error(f"{e}\n\nNothing was changed. Try again in a minute, or check your API key and limits.")
                except Exception as e:
                    s.update(label="Investigation failed", state="error")
                    st.error(f"Unexpected error: {e}")

        if result:
            d, u = result["diagnosis"], result["usage"]
            v = d["verifier"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Claims supported", f"{v['claims_supported']}/{v['claims_total']}")
            m2.metric("Time", f"{u['seconds']} s")
            m3.metric("Tokens in / out", f"{u['input_tokens']:,} / {u['output_tokens']:,}")
            m4.metric("Est. cost (paid tier)", f"${u['cost_usd']:.4f}")
            if d.get("not_enough_evidence"):
                st.warning("Gemini says there is not enough evidence for a confident diagnosis.")

            st.subheader("Ranked root causes")
            for rank, c in enumerate(d["causes"], start=1):
                badge = "🟢 confirmed" if c["status"] == "confirmed" else "🟡 hypothesis"
                ver = "✅ evidence verified" if c["evidence_ok"] else "⚠️ unverified"
                with st.container(border=True):
                    st.markdown(f"### {rank}. `{c['service']}` · {c['cause_type']}")
                    st.markdown(f"{badge} · {ver} · confidence {c['confidence']:.0%}")
                    st.progress(min(max(c["confidence"], 0.0), 1.0))
                    st.write(c["summary"])
                    if c.get("verifier_note"):
                        st.caption(c["verifier_note"])
                    for cl in c["claims"]:
                        mark = "✅" if cl["supported"] else "❌"
                        with st.expander(f"{mark} {cl['text']}"):
                            show_evidence(cl["evidence_ids"], idx)
            if d.get("symptoms"):
                with st.expander(f"Symptoms seen in other services ({len(d['symptoms'])})"):
                    for sy in d["symptoms"]:
                        st.markdown(f"- {sy['text']} " + " ".join(f"`{i}`" for i in sy["evidence_ids"]))
            if d.get("missing_data"):
                st.info("Gemini would like more data: " + "; ".join(d["missing_data"]))

            if scen:
                kc = scen["known_cause"]
                hit = d["causes"] and d["causes"][0]["service"] == kc["service"]
                st.caption(f"Test scenario answer key: `{kc['service']}` · {kc['cause_type']} → "
                           + ("top-1 correct ✅" if hit else "top-1 miss ❌"))

            # ---- 2. engineer review ----
            st.subheader("Engineer review")
            review = store.load(run_id, "review")
            with st.form("review"):
                choice = st.radio("Your decision", ["Confirm", "Correct", "Reject"], horizontal=True)
                svc = st.text_input("Correct service (if correcting)", d["causes"][0]["service"] if d["causes"] else "")
                ctype = st.selectbox("Correct cause type (if correcting)", CAUSE_TYPES)
                note = st.text_area("Note")
                if st.form_submit_button("Save review"):
                    review = {"decision": choice, "service": svc, "cause_type": ctype, "note": note}
                    store.save(run_id, "review", review)
                    store.append_log("reviews", {"run": run_id, **review})
                    st.success("Review saved.")
            if review:
                st.caption(f"Saved review: {review['decision']} · {review.get('service')} · {review.get('note', '')}")

            # ---- 3. proposed action ----
            st.subheader("Proposed fix (needs your approval)")
            act = d.get("proposed_action")
            if not act:
                st.write("No action proposed.")
            else:
                ok, reason, _ = actions.check(act["command"])
                st.code(f"kubectl {act['command'].removeprefix('kubectl ').strip()}", language="bash")
                st.write(f"{act['description']} · risk: **{act['risk']}**")
                (st.success if ok else st.error)(f"Safety check: {reason}")
                b1, b2, b3 = st.columns(3)
                if b1.button("Dry run", disabled=not ok):
                    try:
                        st.code(actions.dry_run(act["command"]) or "(no output)")
                    except KubeError as e:
                        st.error(str(e))
                approved = st.checkbox("I have read the dry run and approve this change", disabled=not ok)
                if b2.button("✅ Approve and run", disabled=not (ok and approved)):
                    try:
                        out = actions.execute(act["command"])
                        store.append_log("actions", {"run": run_id, "command": act["command"], "decision": "approved"})
                        st.success(out or "Done")
                    except KubeError as e:
                        st.error(str(e))
                if b3.button("⛔ Block"):
                    store.append_log("actions", {"run": run_id, "command": act["command"], "decision": "blocked"})
                    st.info("Blocked. Nothing was changed.")

            # ---- 4. postmortem ----
            st.subheader("Postmortem")
            pm = store.load(run_id, "postmortem")
            if st.button("📝 Generate evidence-linked postmortem", disabled=review is None):
                try:
                    with st.spinner("Writing..."):
                        pm = postmortem(d, review or {}, pack)
                        store.save(run_id, "postmortem", pm)
                except GeminiUnavailable as e:
                    st.error(str(e))
            if review is None:
                st.caption("Save your review first; the postmortem uses it.")
            if pm:
                chk = pm["check"]
                st.caption(f"{chk['with_citation']}/{chk['sentences']} sentences cite evidence · "
                           f"{chk['invalid_ids']} invalid IDs")
                st.markdown(pm["markdown"])
                st.download_button("Download postmortem.md", pm["markdown"], file_name=f"postmortem-{run_id}.md")

    with tab_ev:
        st.subheader(f"Evidence pack · run {run_id}")
        q = st.text_input("Filter evidence (service, ID or text)")
        rows = [it for it in pack["items"]
                if not q or q.lower() in json.dumps(it).lower()]
        st.dataframe([{k: it.get(k) for k in ("id", "kind", "service", "count", "text")} for it in rows],
                     width="stretch", hide_index=True)
        with st.expander("Exact text sent to Gemini"):
            st.code(render_pack(pack), language="text")

with tab_res:
    p = config.RUNS_DIR / "results.csv"
    if not p.exists():
        st.info("Run `python evaluate.py` after collecting scenario runs to see RootCite vs the baseline here.")
    else:
        with open(p, encoding="utf-8") as f:
            data = list(csv.DictReader(f))
        cols = st.columns(2)
        for col, method in zip(cols, ("rootcite", "baseline")):
            r = [x for x in data if x["method"] == method]
            if r:
                n = len(r)
                top1 = sum(x["top1_service"] == "True" for x in r) / n
                top3 = sum(x["top3_service"] == "True" for x in r) / n
                secs = sum(float(x["seconds"]) for x in r) / n
                col.markdown(f"#### {method}")
                col.metric("Top-1 accuracy", f"{top1:.0%}")
                col.metric("Top-3 accuracy", f"{top3:.0%}")
                col.metric("Avg time", f"{secs:.1f} s")
        st.dataframe(data, width="stretch", hide_index=True)
