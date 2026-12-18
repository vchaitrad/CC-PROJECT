import streamlit as st
import pandas as pd
import re
from pathlib import Path

from rfds_k8s_service import submit_job
from rfds_integrated import RFDSScheduler
from rfds_node_capacity import NodeCapacityChecker

st.set_page_config(
    page_title="RFDS | Scheduler",
    page_icon="⚡",
    layout="wide"
)

# -------------------- PROFESSIONAL LIGHT UI --------------------

st.markdown("""
<style>
    .stApp {
        background: #F4F7FC;
        color: #172B4D;
    }

    [data-testid="stSidebar"] {
        background: #FFFFFF;
        border-right: 1px solid #E3EAF3;
    }

    .block-container {
        padding-top: 2rem;
        padding-bottom: 3rem;
        max-width: 1450px;
    }

    h1, h2, h3 {
        color: #193B65 !important;
        font-weight: 700 !important;
    }

    .rfds-eyebrow {
        color: #64748B;
        font-size: 12px;
        font-weight: 700;
        letter-spacing: 2px;
        text-transform: uppercase;
    }

    .rfds-subtitle {
        color: #64748B;
        font-size: 15px;
        margin-top: -10px;
    }

    .rfds-status {
        background: #E8F7EF;
        color: #187447;
        border: 1px solid #C6EBD5;
        border-radius: 20px;
        padding: 8px 14px;
        font-size: 12px;
        font-weight: 700;
        text-align: center;
    }

    [data-testid="stMetric"] {
        background: #FFFFFF;
        border: 1px solid #E2EAF4;
        border-radius: 12px;
        padding: 18px;
        box-shadow: 0 3px 12px rgba(30, 55, 90, 0.04);
    }

    [data-testid="stMetricLabel"] {
        color: #64748B;
    }

    [data-testid="stMetricValue"] {
        color: #193B65;
        font-weight: 700;
    }

    [data-testid="stForm"] {
        background: #FFFFFF;
        border: 1px solid #E2EAF4;
        border-radius: 14px;
        padding: 22px;
    }

    [data-testid="stVerticalBlockBorderWrapper"] {
        background: #FFFFFF;
        border-color: #E2EAF4;
        border-radius: 14px;
    }

    .stButton > button,
    .stFormSubmitButton > button {
        background: #2563EB;
        color: #FFFFFF;
        border: none;
        border-radius: 8px;
        font-weight: 600;
        min-height: 42px;
    }

    .stButton > button:hover,
    .stFormSubmitButton > button:hover {
        background: #1D4ED8;
        color: #FFFFFF;
        border: none;
    }

    [data-testid="stDataFrame"] {
        border: 1px solid #E2EAF4;
        border-radius: 10px;
    }

    hr {
        border-color: #E2EAF4;
    }
</style>
""", unsafe_allow_html=True)


# -------------------- SESSION STATE --------------------

if "scheduler" not in st.session_state:
    st.session_state.scheduler = RFDSScheduler()

if "node_checker" not in st.session_state:
    st.session_state.node_checker = NodeCapacityChecker()

if "history" not in st.session_state:
    st.session_state.history = []

if "k8s_jobs" not in st.session_state:
    st.session_state.k8s_jobs = []

if "released_jobs" not in st.session_state:
    st.session_state.released_jobs = set()

scheduler = st.session_state.scheduler


# -------------------- SIDEBAR --------------------

with st.sidebar:
    st.markdown("## ⚡ RFDS")
    st.caption("Resource Fairness & Deadline Scheduler")
    st.divider()

    st.markdown("### System Status")
    st.success("Scheduler Ready")

    st.markdown("**Resource Capacity**")
    st.write("CPU: 4000m")
    st.write("Memory: 5.32 GiB")

    st.markdown("**Kubernetes Namespace**")
    st.code("rfds-validation", language=None)

    st.divider()
    st.markdown("### Controls")

    if st.button("Reset Demo", use_container_width=True):
        st.session_state.scheduler = RFDSScheduler()
        st.session_state.node_checker = NodeCapacityChecker()
        st.session_state.history = []
        st.session_state.k8s_jobs = []
        st.session_state.released_jobs = set()
        st.rerun()

    st.caption("RFDS Research Prototype")


# -------------------- DASHBOARD HEADER --------------------

header_left, header_right = st.columns([5, 1])

with header_left:
    st.markdown(
        '<div class="rfds-eyebrow">INTELLIGENT WORKLOAD MANAGEMENT</div>',
        unsafe_allow_html=True
    )
    st.title("RFDS Dashboard")
    st.markdown(
        '<div class="rfds-subtitle">'
        'Resource fairness, deadline awareness and predictive scheduling'
        '</div>',
        unsafe_allow_html=True
    )

with header_right:
    st.markdown(
        '<div class="rfds-status">● SYSTEM READY</div>',
        unsafe_allow_html=True
    )

st.write("")


# -------------------- OVERVIEW CARDS --------------------

st.markdown("### Cluster Overview")

c1, c2, c3 = st.columns(3)

c1.metric("CPU Capacity", "4000m")
c2.metric("Memory Capacity", "5.32 GiB")
c3.metric("Scheduling Engine", "Active")

st.write("")


# -------------------- JOB SUBMISSION --------------------

st.markdown("### Job Management")
st.caption("Configure workload requirements and submit a scheduling request.")

with st.container(border=True):
    st.markdown("#### Submit a New Job")
    st.caption("Enter the workload details below.")

    with st.form("job"):
        col1, col2 = st.columns(2)

        with col1:
            job_id = st.text_input("Job ID", "DEMO-001")
            tenant = st.selectbox("Tenant", ["tenant-A", "tenant-B"])
            task_type = st.number_input(
                "Task Type", min_value=0, value=1
            )
            instances = st.number_input(
                "Instances", min_value=1, value=10
            )

        with col2:
            deadline = st.number_input(
                "Deadline (seconds)", min_value=1, value=300
            )
            cpu = st.number_input(
                "CPU (millicores)", min_value=1, value=100
            )
            memory = st.number_input(
                "Memory (GiB)", min_value=0.01, value=0.39
            )

        submit = st.form_submit_button(
            "⚡ Schedule Job",
            use_container_width=True
        )


# -------------------- SCHEDULING DECISION --------------------

if submit:
    job_id = job_id.strip().lower().replace("_", "-")
    if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", job_id):
        st.error("Job ID must contain only lowercase letters, numbers and hyphens.")
        st.stop()

    job = {
        "job_id": job_id,
        "tenant": tenant,
        "task_type": task_type,
        "instance_num": int(instances),
        "plan_cpu": float(cpu),
        "plan_mem": float(memory),
        "deadline": float(deadline)
    }

    try:
        # Eq (6) is resolved first so Eq (3)/Eq (4) can use the actual
        # node's measured (or explicitly zero) start delay.
        checker = st.session_state.node_checker
        mem_mib = int(round(job["plan_mem"] * 1024))
        job["feasible_nodes"] = checker.feasible_nodes(
            job["plan_cpu"], mem_mib
        )
        node, eq6_score, _ = checker.select_and_reserve(
            job["job_id"], job["plan_cpu"], mem_mib
        )
        if node is None:
            st.warning(
                "DEFER: no Ready node has enough free CPU and memory. "
                "No reservation was made."
            )
            st.stop()

        job["selected_node"] = node
        results, admitted = scheduler.schedule([job], now=0)
        result = results[0]
        result["eq6_node"] = node
        result["eq6_score"] = eq6_score
        st.session_state.history.insert(0, result)

        if result["decision"] != "ADMIT":
            checker.release(job["job_id"])
        else:
            try:
                created = submit_job(job, node)
                st.session_state.k8s_jobs.append({
                    "job_id": created.metadata.name,
                    "tenant": job["tenant"],
                    "plan_cpu": job["plan_cpu"],
                    "plan_mem": job["plan_mem"],
                    "status": "PENDING",
                    "node": node,
                    "accounting_started": False
                })
                st.success(
                    f"Kubernetes Job submitted: {created.metadata.name} "
                    f"on {node} (Eq6 score {eq6_score:.4f})"
                )
            except Exception as exc:
                # Creation could not be confirmed: undo both reservations.
                scheduler.release_reservation(job["job_id"])
                checker.release(job["job_id"])
                st.error(
                    f"Submission could not be confirmed: {exc}. "
                    "Reservations were released; retry this Job ID."
                )

        st.write("")
        st.markdown("### Scheduling Decision")

        with st.container(border=True):
            if result["decision"] == "ADMIT":
                st.success("JOB ADMITTED")
            elif result["decision"] == "DEFER":
                st.warning("JOB DEFERRED")
            else:
                st.error("JOB REJECTED")

            st.markdown(f"**Reason:** {result['reason']}")

            st.divider()
            st.markdown("#### Runtime Predictions")

            a, b, c = st.columns(3)
            a.metric("P50 Runtime", f'{result["p50"]:.2f} sec')
            b.metric("P80 Runtime", f'{result["p80"]:.2f} sec')
            c.metric("P90 Runtime", f'{result["p90"]:.2f} sec')

            st.markdown("#### Scheduling Analysis")

            a, b, c = st.columns(3)
            a.metric("Risk Level", result["risk"])
            b.metric("Deadline Slack", f'{result["slack"]:.1f} sec')
            c.metric("Fairness Share", f'{result["fairness"]:.3f}')

            eq3 = result.get("eq3_risk_probability")
            eq4 = result.get("eq4_slack")
            st.caption(
                f'Eq(3) risk={("-" if eq3 is None else f"{eq3:.3f}")} '
                f'[{result.get("risk_source", "n/a")}] | '
                f'Eq(4) slack={("-" if eq4 is None else f"{eq4:.1f} s")} | '
                f'Eq(5) priority={result.get("priority_score", 0):.3f} | '
                f'Eq(6) node={result.get("eq6_node", "-")}'
            )

    except Exception as e:
        st.error(f"Scheduling error: {e}")


# -------------------- SCHEDULING HISTORY --------------------

st.write("")
st.markdown("### Scheduling Activity")
st.caption("Review previous scheduling decisions.")

with st.container(border=True):
    if st.session_state.history:
        st.dataframe(
            pd.DataFrame(st.session_state.history),
            width="stretch",
            hide_index=True
        )
    else:
        st.info("No scheduling activity yet. Submit a job to get started.")


# -------------------- KUBERNETES MONITORING --------------------

st.write("")
st.markdown("### Kubernetes Monitoring")
st.caption("Live cluster information from the rfds-validation namespace.")

try:
    from kubernetes import client, config

    config.load_kube_config()

    core = client.CoreV1Api()
    batch = client.BatchV1Api()

    nodes = core.list_node().items
    pods = core.list_namespaced_pod("rfds-validation").items
    jobs = batch.list_namespaced_job("rfds-validation").items
    jobs_by_name = {j.metadata.name: j for j in jobs}

    for tracked in st.session_state.k8s_jobs:
        kjob = jobs_by_name.get(tracked["job_id"])
        if kjob is None:
            continue

        status = kjob.status
        if (status.succeeded or 0) > 0:
            tracked["status"] = "COMPLETED"
        elif (status.failed or 0) > 0:
            tracked["status"] = "FAILED"
        elif (status.active or 0) > 0:
            tracked["status"] = "RUNNING"
        else:
            tracked["status"] = "PENDING"

        if (
            tracked["status"] == "RUNNING"
            and not tracked.get("accounting_started", False)
        ):
            scheduler.start_active_usage(
                tracked["tenant"], tracked["plan_cpu"],
                tracked["plan_mem"], job_id=tracked["job_id"]
            )
            tracked["accounting_started"] = True

        if (
            tracked["status"] in ("COMPLETED", "FAILED")
            and tracked["job_id"] not in st.session_state.released_jobs
        ):
            if tracked.get("accounting_started", False):
                scheduler.stop_active_usage(
                    tracked["tenant"], tracked["plan_cpu"],
                    tracked["plan_mem"], job_id=tracked["job_id"]
                )
                tracked["accounting_started"] = False
            scheduler.release_reservation(tracked["job_id"])
            st.session_state.node_checker.release(tracked["job_id"])
            st.session_state.released_jobs.add(tracked["job_id"])

    ready = sum(
        any(
            c.type == "Ready" and c.status == "True"
            for c in (n.status.conditions or [])
        )
        for n in nodes
    )

    running = sum(p.status.phase == "Running" for p in pods)
    completed = sum((j.status.succeeded or 0) > 0 for j in jobs)
    failed = sum((j.status.failed or 0) > 0 for j in jobs)

    with st.container(border=True):
        a, b, c, d = st.columns(4)

        a.metric("Ready Nodes", f"{ready}/{len(nodes)}")
        b.metric("Running Pods", running)
        c.metric("Completed Jobs", completed)
        d.metric("Failed Jobs", failed)

        st.markdown("#### Live Kubernetes Execution")

        pod_by_job = {}
        for pod in pods:
            for owner in (pod.metadata.owner_references or []):
                if owner.kind == "Job":
                    pod_by_job[owner.name] = pod

        execution_rows = []

        for job in jobs:
            pod = pod_by_job.get(job.metadata.name)

            if (job.status.succeeded or 0) > 0:
                job_status = "COMPLETED"
            elif (job.status.failed or 0) > 0:
                job_status = "FAILED"
            elif (job.status.active or 0) > 0:
                job_status = "RUNNING"
            else:
                job_status = "PENDING"

            execution_rows.append({
                "Job ID": job.metadata.name,
                "Pod": pod.metadata.name if pod else "Waiting for Pod",
                "Execution Node": (
                    pod.spec.node_name
                    if pod and pod.spec.node_name else "Not assigned"
                ),
                "Pod Status": pod.status.phase if pod else "Not created",
                "Job Status": job_status,
                "Pod IP": (
                    pod.status.pod_ip
                    if pod and pod.status.pod_ip else "-"
                )
            })

        if execution_rows:
            st.dataframe(
                execution_rows,
                width="stretch",
                hide_index=True
            )
        else:
            st.info("No Kubernetes Jobs found.")


        with st.expander("View Kubernetes Job Details"):
            st.dataframe(
                [{
                    "Job": j.metadata.name,
                    "Status": (
                        "COMPLETED" if (j.status.succeeded or 0) > 0
                        else "FAILED" if (j.status.failed or 0) > 0
                        else "RUNNING" if (j.status.active or 0) > 0
                        else "PENDING"
                    ),
                    "Completed": j.status.succeeded or 0,
                    "Failed": j.status.failed or 0,
                    "Active": j.status.active or 0
                } for j in jobs],
                width="stretch",
                hide_index=True
            )

except Exception as e:
    st.warning(f"Kubernetes connection unavailable: {e}")


# -------------------- EXPERIMENT RESULTS --------------------

st.write("")
st.markdown("### Experiment Results")
st.caption(
    "Values below are read from result files in this repository. "
    "No results are generated or estimated by the dashboard."
)

tab_a, tab_b, tab_c = st.tabs([
    "Part A - dispatcher", "Part B - live Kubernetes", "Model validation"
])

with tab_a:
    for label, path in (
        ("Baseline comparison", "results/baseline_comparison.csv"),
        ("Policy comparison (trace replay)",
         "results/policy_comparison_trace_replay.csv"),
    ):
        source = Path(path)
        if source.exists():
            st.markdown(f"**{label}** (`{path}`)")
            st.dataframe(
                pd.read_csv(source), width="stretch", hide_index=True
            )
            if "trace replay" in label.lower():
                st.caption(
                    "Historical Part B trace-replay result. Produced by a "
                    "script that is not in this repository; assumptions "
                    "(deadlines, tenants, runtimes) are not documented. "
                    "Shown for reference only and must not be pooled with "
                    "the reconstruction in tab B."
                )
        else:
            st.info(f"{label}: {path} not found")
    summary_file = Path("summary.txt")
    if summary_file.exists():
        with st.expander("summary.txt"):
            st.code(summary_file.read_text(encoding="utf-8"), language="text")

with tab_b:
    found_telemetry = False
    for label, path in (
        ("Run summary", "results/k8s_experiment_runs.csv"),
        ("Job telemetry", "results/k8s_job_telemetry.csv"),
        ("Scheduling delays", "validation/node_start_delay.csv"),
        ("Fairness time series", "results/k8s_fairness_timeseries.csv"),
        ("Retry events", "results/k8s_retry_telemetry.csv"),
        ("Trace replay (reconstruction)",
         "results/trace_replay_reconstruction.csv"),
        ("Trace replay sensitivity",
         "results/trace_replay_sensitivity.csv"),
    ):
        source = Path(path)
        if source.exists() and source.stat().st_size > 0:
            found_telemetry = True
            st.markdown(f"**{label}** (`{path}`)")
            st.dataframe(
                pd.read_csv(source).tail(50),
                width="stretch", hide_index=True
            )
            if label == "Trace replay (reconstruction)":
                st.caption(
                    "New reconstruction of the 102-job trace replay using "
                    "genuinely measured Kubernetes calibration runtimes "
                    "(validation/kubernetes_cpu_extended.csv). Tenant labels "
                    "are derived from row parity and deadlines are derived "
                    "(2.0 × learned P90), i.e. synthetic. This is a separate "
                    "experiment from the historical trace replay in tab A; "
                    "the two use different assumptions and must not be "
                    "pooled or interpreted as the same result."
                )
    if not found_telemetry:
        st.info(
            "No live telemetry yet. Run "
            "`python3 rfds_concurrent_dispatch.py --jobs 6` to collect it."
        )

with tab_c:
    source = Path("validation/alibaba_holdout_metrics.csv")
    if source.exists():
        st.dataframe(
            pd.read_csv(source), width="stretch", hide_index=True
        )
        st.caption(
            "Held-out Alibaba trace metrics. The README documents that "
            "these predictions did not transfer to local test jobs."
        )
    else:
        st.info("Holdout metrics file not found.")

    for label, path in (
        ("Conformal calibration", "results/conformal_calibration.csv"),
        ("Part A statistical tests", "results/statistical_tests.csv"),
    ):
        source = Path(path)
        if source.exists() and source.stat().st_size > 0:
            st.markdown(f"**{label}** (`{path}`)")
            st.dataframe(
                pd.read_csv(source), width="stretch", hide_index=True
            )


# -------------------- FOOTER --------------------

st.divider()
st.caption(
    "RFDS | Machine Learning | Admission Control | "
    "Resource Fairness | Kubernetes"
)
