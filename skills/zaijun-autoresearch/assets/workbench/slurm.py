"""Read Slurm for the jobs identified by the project's existing receipts."""

import getpass
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timezone


ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING", "SUSPENDED", "RESIZING", "SIGNALING", "STAGE_OUT"}
FAILED = {"CANCELLED", "FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED", "REVOKED"}
QUEUE_FIELDS = "JobID:48|,Name:128|,State:24|,CPUs:12|,tres-alloc:256|,tres-per-job:256|,Reason:100"


def amount(spec):
    if not spec or spec in {"N/A", "(null)", "(N/A)"}:
        return {"cpu": None, "gpu": None}
    fields = {key: int(value) for key, value in re.findall(r"([\w/:.-]+)[=:](\d+)(?=,|$)", spec)}
    typed = sum(value for key, value in fields.items() if key.startswith(("gres/gpu:", "gres:gpu:", "gpu:")))
    gpu = next((fields[key] for key in ("gres/gpu", "gres:gpu", "gpu") if key in fields), typed)
    return {"cpu": fields.get("cpu"), "gpu": gpu if fields else None}


def query(args):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def slug_state(state):
    return state.split(" ", 1)[0].rstrip("+")


def iso_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return None


def parse_queue(text, jobs, extended):
    found = {}
    for line in text.splitlines():
        row = [value.strip() for value in line.split("|", 6 if extended else 4)]
        if len(row) != (7 if extended else 5):
            continue
        job_id, name, state, cpu = row[:4]
        if job_id not in jobs or (jobs[job_id]["name"] and name != jobs[job_id]["name"]):
            continue
        state = slug_state(state)
        allocation, request = (amount(row[4]), amount(row[5])) if extended else (amount(""), amount(""))
        if state in ACTIVE and allocation["cpu"] is None and cpu.isdecimal():
            allocation["cpu"] = int(cpu)
        if state == "PENDING" and request["cpu"] is None and cpu.isdecimal():
            request["cpu"] = int(cpu)
        # Some Slurm versions expose the request through tres-alloc for pending jobs.
        if state == "PENDING" and request["gpu"] is None:
            request["gpu"] = allocation["gpu"]
        found[job_id] = {"state": state, "allocation": allocation if state in ACTIVE else amount(""),
                         "request": request, "reason": row[-1]}
    return found


def parse_accounting(text, jobs):
    found = {}
    for line in text.splitlines():
        row = [value.strip() for value in line.split("|")]
        if len(row) < 9:
            continue
        job_id, name, state, start, end, seconds, allocated, requested, cpu = row[:9]
        if job_id not in jobs or (jobs[job_id]["name"] and name != jobs[job_id]["name"]):
            continue
        allocation = amount(allocated)
        if allocation["cpu"] is None and cpu.isdecimal() and int(cpu):
            allocation["cpu"] = int(cpu)
        found[job_id] = {"state": slug_state(state), "start": iso_time(start), "end": iso_time(end), "allocation": allocation,
                         "request": amount(requested), "seconds": int(seconds) if seconds.isdecimal() else None}
    return found


def fill_missing(first, second):
    return {unit: first[unit] if first[unit] is not None else second[unit] for unit in ("cpu", "gpu")}


class Scheduler:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.last_queue = {}
        self.last_history = {}

    def observe(self, receipts):
        groups = defaultdict(list)
        for job in receipts:
            if not job.get("conflict"):
                groups[job["cluster"]].append(job)
        jobs = []
        queue_times = []
        history_times = []
        failed_queue = failed_history = 0
        observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for cluster, cluster_jobs in groups.items():
            mapping = {job["id"]: job for job in cluster_jobs}
            cluster_options = ["--clusters=" + cluster] if cluster else []
            # Query the queue once per cluster so expired job IDs cannot abort live lookup.
            queue_options = ["--noheader", "--user=" + getpass.getuser(), *cluster_options]
            queue = query(["squeue", *queue_options, "--Format=" + QUEUE_FIELDS]) if self.enabled else None
            extended = queue is not None
            if self.enabled and queue is None:
                queue = query(["squeue", *queue_options, "--format=%i|%j|%T|%C|%R"])
            current = parse_queue(queue, mapping, extended) if queue is not None else {}
            # Slurm limits command-line input size; keep each ID query bounded.
            for offset in range(0, len(cluster_jobs), 150):
                ids = [job["id"] for job in cluster_jobs[offset:offset + 150]]
                batch = {job_id: mapping[job_id] for job_id in ids}
                options = ["--jobs=" + ",".join(ids), *cluster_options]
                history = query(["sacct", "--allocations", "--noheader", "--parsable2",
                                 "--format=JobIDRaw,JobName%128,State%48,Start,End,ElapsedRaw,AllocTRES%256,ReqTRES%256,AllocCPUS",
                                 *options]) if self.enabled else None
                accounting = parse_accounting(history, batch) if history is not None else {}
                failed_queue += queue is None
                failed_history += history is None
                for job_id, receipt in batch.items():
                    identity = (receipt["key"], receipt["name"])
                    if queue is not None:
                        self.last_queue[identity] = (current.get(job_id, {}), observed_at)
                    if history is not None:
                        previous, previous_at = self.last_history.get(identity, ({}, None))
                        resolved = accounting.get(job_id) or previous
                        self.last_history[identity] = (resolved, observed_at if job_id in accounting else previous_at)
                    live, queue_at = self.last_queue.get(identity, ({}, None))
                    past, history_at = self.last_history.get(identity, ({}, None))
                    if queue_at:
                        queue_times.append(queue_at)
                    if history_at:
                        history_times.append(history_at)
                    state = live.get("state") if queue is not None else None
                    terminal = past.get("state")
                    if not state and (terminal == "COMPLETED" or terminal in FAILED):
                        state = terminal
                    if not state and receipt["recorded_status"] in {"succeeded", "failed"}:
                        state = slug_state(receipt["recorded_state"]) if isinstance(receipt["recorded_state"], str) else None
                        state = state or {"succeeded": "COMPLETED", "failed": "FAILED"}[receipt["recorded_status"]]
                    state = state or live.get("state") or "UNKNOWN"
                    jobs.append(dict(receipt, state=state, live_state=live.get("state"), fresh=queue is not None,
                                     queue_at=queue_at, allocation=fill_missing(live.get("allocation", amount("")), past.get("allocation", amount(""))),
                                     request=fill_missing(live.get("request", amount("")), past.get("request", amount(""))),
                                     start=past.get("start"), end=past.get("end"), seconds=past.get("seconds"),
                                     reason=live.get("reason")))
        for receipt in receipts:
            if receipt.get("conflict"):
                jobs.append(dict(receipt, state="UNKNOWN", live_state=None, fresh=False, allocation=amount(""), request=amount("")))
        if not receipts:
            mode = "empty"
        elif not self.enabled:
            mode = "disabled"
        elif not groups or (failed_queue and not queue_times):
            mode = "unavailable"
        elif failed_queue:
            mode = "stale"
        else:
            mode = "live"
        return {"mode": mode, "queue_at": min(queue_times, default=None), "history_at": min(history_times, default=None),
                "history_partial": bool(failed_history), "jobs": jobs}
