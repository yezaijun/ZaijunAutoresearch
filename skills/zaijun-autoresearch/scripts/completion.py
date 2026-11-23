#!/usr/bin/env python3
"""Publish completion, optionally notify a Codex thread, or wait quietly."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def read_object(path):
    result = json.loads(path.read_text())
    if not isinstance(result, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return result


def read_receipt(path):
    receipt = read_object(path)
    if not receipt.get("job_name"):
        raise ValueError(f"Missing submission identity: {path}")
    return receipt


def publish(receipt_path, status, job_id=None, state=None, exit_code=None, error=None):
    receipt = read_receipt(receipt_path)
    actual_id = str(job_id or receipt.get("job_id") or "")
    if not actual_id or (receipt.get("job_id") and actual_id != str(receipt["job_id"])):
        raise ValueError("Completion job ID is missing or differs from the submission")
    if status == "succeeded" and exit_code not in (None, "0", "0:0"):
        raise ValueError("A non-zero exit code cannot be recorded as success")
    event = {
        "job_name": receipt["job_name"], "job_id": actual_id,
        "cluster": receipt.get("cluster"), "status": status,
        "state": state, "exit_code": exit_code, "error": error,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    destination = receipt_path.parent / "completion.json"
    # Serialize reconciliation; readers always see a complete atomic event.
    with (destination.parent / ".completion.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists():
            existing = read_object(destination)
            identity = ("job_name", "job_id")
            if (any(existing.get(key) != event[key] for key in identity)
                    or (existing.get("cluster") and event["cluster"]
                        and existing["cluster"] != event["cluster"])):
                raise ValueError(f"Conflicting completion event: {destination}")
            if existing.get("status") == "unknown":
                if status == "unknown":
                    return existing
                event["previous"] = existing
            elif existing.get("status") in {"succeeded", "failed"}:
                if status == "unknown" or all(existing.get(key) == event[key]
                                               for key in ("status", "state", "exit_code")):
                    return existing
                raise ValueError(f"Conflicting completion event: {destination}")
            else:
                raise ValueError(f"Invalid completion event: {destination}")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         prefix=".completion-", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(event, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return event


def collect(receipt_path):
    receipt = read_receipt(receipt_path)
    if not receipt.get("job_id"):
        raise ValueError("Reconcile the submission job ID before collecting completion")
    command = ["sacct", "--allocations", "--noheader", "--parsable2",
               "--jobs=" + str(receipt["job_id"]), "--format=JobIDRaw,JobName%80,State%40,ExitCode"]
    if receipt.get("cluster"):
        command.append("--clusters=" + receipt["cluster"])
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        return publish(receipt_path, "unknown", error=str(error))
    state, exit_code = None, None
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            fields = line.split("|")
            if (len(fields) >= 4 and fields[0].strip() == str(receipt["job_id"])
                    and fields[1].strip() == receipt["job_name"]):
                state, exit_code = fields[2].strip(), fields[3].strip()
                break
    normalized = (state or "").split(" ")[0].rstrip("+")
    if normalized == "COMPLETED" and exit_code:
        status = "succeeded" if exit_code == "0:0" else "failed"
    elif normalized in {"FAILED", "TIMEOUT", "CANCELLED", "OUT_OF_MEMORY", "NODE_FAIL",
                        "BOOT_FAIL", "DEADLINE", "REVOKED", "SPECIAL_EXIT"}:
        status = "failed"
    else:
        status = "unknown"
    error = (result.stderr.strip() or "Accounting result is missing or not terminal") if status == "unknown" else None
    return publish(receipt_path, status, state=state, exit_code=exit_code, error=error)


def wait(receipt_paths, timeout, interval):
    expected = [(path, read_receipt(path)) for path in receipt_paths]
    for path, receipt in expected:
        if not receipt.get("job_id"):
            raise ValueError(f"Submission job ID is unresolved: {path}")
    deadline = time.monotonic() + timeout
    while True:
        events = []
        for path, receipt in expected:
            event_path = path.parent / "completion.json"
            if not event_path.exists():
                continue
            event = read_object(event_path)
            if (event.get("job_name") != receipt["job_name"]
                    or str(event.get("job_id")) != str(receipt["job_id"])):
                raise ValueError(f"Completion identity mismatch: {event_path}")
            if event.get("status") not in {"succeeded", "failed", "unknown"}:
                raise ValueError(f"Invalid completion status: {event_path}")
            events.append(dict(event, receipt=str(path)))
        if any(event["status"] != "succeeded" for event in events):
            return {"status": "attention", "events": events}, 1
        if len(events) == len(expected):
            return {"status": "ready", "events": events}, 0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"status": "wait_expired", "events": events,
                    "pending": [str(path) for path, _ in expected
                                if not (path.parent / "completion.json").exists()]}, 2
        time.sleep(min(interval, remaining))


def notify(receipt_path, thread, codex="codex", remote=None, state_path=None, message=None):
    """Request continuation once; a queued message is not proof that the agent resumed."""
    receipt = read_receipt(receipt_path)
    event_path = receipt_path.parent / "completion.json"
    event = read_object(event_path)
    if (any(str(event.get(key)) != str(receipt.get(key)) for key in ("job_name", "job_id"))
            or (event.get("cluster") and receipt.get("cluster")
                and event["cluster"] != receipt["cluster"])):
        raise ValueError("Completion identity differs from the submission")
    if event.get("status") not in {"succeeded", "failed", "unknown"}:
        raise ValueError("Record completion before notifying Codex")
    destination = receipt_path.parent / "notification.json"
    with (receipt_path.parent / ".notification.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists():
            previous = read_object(destination)
            if previous["thread"] != thread or previous.get("remote") != remote:
                raise ValueError("Existing notification targets a different Codex thread/server")
            return previous

        def save(record):
            temporary = destination.with_suffix(".tmp")
            temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(destination)

        record = {"thread": thread, "remote": remote, "job_id": receipt["job_id"],
                  "created_at": datetime.now(timezone.utc).isoformat(), "status": "dispatching"}
        if state_path and read_object(state_path).get("stop_requested"):
            record.update(status="suppressed", reason="Research stop requested")
            save(record)
            return record
        text = message or (
            f"实验完成事件：{receipt['job_name']}，job_id={receipt['job_id']}，状态={event['status']}。\n"
            f"回执：{receipt_path}\n完成记录：{event_path}\n"
            "先核对实际产物、停止意图与剩余预算，再按已授权任务处理结果；"
            "不要重置暂停/停止目标或重复提交。核对后在回执目录保存 notification-ack.json，"
            "记录 thread_id、job_id、received_at 和核对结论，作为实际续接证据。"
        )
        command = [str(codex), "queue", "--thread", thread, "--message", text, "--resume"]
        if remote:
            command.extend(["--remote", remote])
        record["command"] = command
        save(record)  # Persist intent before the external action; never blindly resend.
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=45)
            record.update(status="queued" if result.returncode == 0 else "unknown",
                          returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
        except (OSError, subprocess.SubprocessError) as error:
            record.update(status="unknown", error=str(error))
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        save(record)
        return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    record = commands.add_parser("record", help="Publish an outcome from an existing project runner")
    record.add_argument("receipt", type=Path)
    record.add_argument("--status", choices=("succeeded", "failed", "unknown"), required=True)
    record.add_argument("--job-id", help="Actual job ID if the submission receipt is still being written")
    record.add_argument("--exit-code")
    collector = commands.add_parser("collect", help="Collect sacct once, normally from an afterany job")
    collector.add_argument("receipt", type=Path)
    notifier = commands.add_parser("notify", help="Request Codex continuation after recording completion")
    notifier.add_argument("receipt", type=Path)
    notifier.add_argument("--thread", required=True)
    notifier.add_argument("--codex", default="codex", help="Codex executable on the callback host")
    notifier.add_argument("--remote", help="Explicit Codex app-server endpoint when needed")
    notifier.add_argument("--state", type=Path, help="Project run state; suppress if stop_requested")
    notifier.add_argument("--message-file", type=Path, help="Optional scoped continuation prompt")
    waiter = commands.add_parser("wait", help="Wait for all successes, or return early on failure/unknown")
    waiter.add_argument("receipts", type=Path, nargs="+")
    waiter.add_argument("--timeout", type=float, required=True, help="Maximum wait seconds, not an ETA")
    waiter.add_argument("--interval", type=float, default=5, help="Local event-file check interval")
    args = parser.parse_args(argv)
    try:
        if args.action == "wait":
            if not math.isfinite(args.timeout) or not math.isfinite(args.interval) or args.timeout < 0 or args.interval <= 0:
                parser.error("Timeout must be non-negative and interval positive")
            result, code = wait([p.resolve() for p in args.receipts], args.timeout, args.interval)
        elif args.action == "collect":
            result, code = collect(args.receipt.resolve()), 0
        elif args.action == "notify":
            message = args.message_file.read_text(encoding="utf-8") if args.message_file else None
            result = notify(args.receipt.resolve(), args.thread, args.codex, args.remote, args.state, message)
            code = 0 if result["status"] in {"queued", "suppressed"} else 1
        else:
            result, code = publish(args.receipt.resolve(), args.status,
                                   job_id=args.job_id, exit_code=args.exit_code), 0
        print(json.dumps(result, ensure_ascii=False))
        return code
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False))
        return 3
    except KeyboardInterrupt:
        print(json.dumps({"status": "interrupted"}))
        return 130


if __name__ == "__main__":
    sys.exit(main())
