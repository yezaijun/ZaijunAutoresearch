"""Summarize Codex session metadata or an explicitly supplied audit export."""

import csv
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path


TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
EVENTS = {
    "session_meta", "turn_context", "token_usage_record", "task_started",
    "task_complete", "turn_aborted", "token_count", "thread_settings_applied",
}
EVENT_MARKERS = tuple(json.dumps(event).encode() for event in EVENTS)


def count(value):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return result if result.tzinfo else None


def agent_usage(path, project):
    if path is None:
        return {"status": "unconfigured"}
    turns = {}
    required = {"project", "kind", "thread_id", "turn_id", "start", "end", "duration_ms", "requests", *TOKEN_FIELDS}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not required.issubset(reader.fieldnames or ()):
                return {"status": "unavailable", "source": "csv"}
            for row in reader:
                chat, turn, kind = row["thread_id"], row["turn_id"], row["kind"]
                if row["project"] == project and kind in {"user", "subagent"} and chat and turn:
                    turns[chat, turn] = row
    except (OSError, UnicodeError, csv.Error):
        return {"status": "unavailable", "source": "csv"}
    return summarize(turns, "csv")


def summarize(turns, source):
    if not turns:
        return {"status": "empty", "source": source}

    starts, ends, durations, measured = [], [], [], []
    for row in turns.values():
        if start := timestamp(row["start"]):
            starts.append(start)
        if end := timestamp(row["end"]):
            ends.append(end)
        duration = count(row.get("duration_ms"))
        if duration is not None:
            durations.append(duration)
        token_counts = tuple(count(row.get(key)) for key in TOKEN_FIELDS)
        if count(row["requests"]) and None not in token_counts:
            measured.append(token_counts)
    tokens = dict(zip(("input", "output", "total"), map(sum, zip(*measured)))) if measured else None
    return {
        "status": "snapshot", "source": source,
        "chats": len({chat for (chat, _), row in turns.items() if row["kind"] == "user"}),
        "subagents": len({chat for (chat, _), row in turns.items() if row["kind"] == "subagent"}),
        "turns": len(turns), "tokens": tokens, "token_turns": len(measured),
        "duration_ms": sum(durations) if durations else None, "timed_turns": len(durations),
        "start": min(starts).isoformat() if starts else None, "end": max(ends).isoformat() if ends else None,
    }


def token_values(value):
    if not isinstance(value, dict):
        return None
    fields = tuple(count(value.get(key)) for key in TOKEN_FIELDS)
    return fields if None not in fields else None


def rollout_turns(path):
    """Keep only timing, project identity and measured usage from a session file."""
    turns = {}
    thread = current = cwd = kind = None
    replaying = False
    previous_total = None
    with path.open("rb") as stream:
        for line in stream:
            if not any(marker in line for marker in EVENT_MARKERS):
                continue
            try:
                event = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            if not isinstance(event, dict) or not isinstance(event.get("payload"), dict):
                continue
            payload = event["payload"]
            event_type = payload.get("type") if event.get("type") == "event_msg" else event.get("type")
            if event_type == "session_meta":
                if thread:
                    replaying = replaying or payload.get("id") != thread
                    continue
                thread = payload.get("id")
                source = payload.get("source")
                kind = payload.get("thread_source") or ("subagent" if isinstance(source, dict) and "subagent" in source else "user")
                cwd = payload.get("cwd")
                if kind not in {"user", "subagent"}:
                    break
                continue
            if replaying:
                if event_type == "thread_settings_applied" and payload.get("thread_id") == thread:
                    replaying = False
                continue
            if not isinstance(thread, str) or not thread or (payload.get("thread_id") or thread) != thread:
                continue
            if not isinstance(event_type, str) or event_type not in EVENTS:
                continue
            if event_type in {"task_started", "turn_context"}:
                current = payload.get("turn_id") or current
            if event_type == "turn_context":
                cwd = payload.get("cwd") or cwd
            turn = payload.get("turn_id") or current
            usage = None
            if event_type == "token_count":
                info = payload.get("info") or {}
                total = token_values(info.get("total_token_usage")) if isinstance(info, dict) else None
                if total is None or total == previous_total:
                    continue
                delta = tuple(new - old for new, old in zip(total, previous_total)) if previous_total else ()
                usage = delta if delta and min(delta) >= 0 else token_values(info.get("last_token_usage"))
                previous_total = total
            stamp = event.get("timestamp")
            if not isinstance(turn, str) or not turn or timestamp(stamp) is None:
                continue
            row = turns.setdefault((thread, turn), {
                "kind": kind, "cwd": cwd, "start": stamp, "end": stamp,
                "responses": {}, "legacy": [0, 0, 0],
            })
            row["end"] = stamp
            if event_type in {"task_started", "turn_context"}:
                row["cwd"] = cwd
                if event_type == "task_started":
                    row["start"] = stamp
                    row["started"] = True
            elif event_type in {"task_complete", "turn_aborted"}:
                row["duration_ms"] = payload.get("duration_ms")
                if count(row["duration_ms"]) is None and row.get("started"):
                    row["duration_ms"] = max(0, round((timestamp(stamp) - timestamp(row["start"])).total_seconds() * 1000))
            elif event_type == "token_usage_record" and (values := token_values(payload.get("usage"))) is not None:
                row["responses"][payload.get("response_id") or (thread, turn, stamp)] = values
            elif usage is not None:
                row["legacy"] = [value + delta for value, delta in zip(row["legacy"], usage)]
    return turns


class CodexUsage:
    def __init__(self, projects, root=None):
        self.root = Path(root or os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
        self.projects = sorted(projects, key=lambda path: len(path.parts), reverse=True)
        self.files = {}
        self.results = None
        self.lock = threading.Lock()
        self.scanning = False
        self.next_scan = 0

    def observe(self, project):
        with self.lock:
            if not self.scanning and time.monotonic() >= self.next_scan:
                self.scanning = True
                threading.Thread(target=self.refresh, daemon=True).start()
            result = {"status": "loading"} if self.results is None else self.results[project]
            return {**result, "source": "codex"}

    def refresh(self):
        try:
            self.results = self.scan()
        except OSError:
            if self.results is None:
                self.results = {project: {"status": "unavailable"} for project in self.projects}
        finally:
            with self.lock:
                self.scanning = False
                self.next_scan = time.monotonic() + 30

    def scan(self):
        folders = [self.root / directory for directory in ("archived_sessions", "sessions")]
        if not any(folder.is_dir() for folder in folders):
            return {project: {"status": "unavailable"} for project in self.projects}
        files, turns = {}, {}
        for folder in folders:
            for path in sorted(folder.rglob("rollout-*.jsonl")):
                if path.is_symlink():
                    continue
                try:
                    stat = path.stat()
                    signature = stat.st_ino, stat.st_mtime_ns, stat.st_size
                    cached = self.files.get(path)
                    rows = cached[1] if cached and cached[0] == signature else rollout_turns(path)
                except OSError:
                    continue
                files[path] = signature, rows
                turns.update(rows)
        self.files = files
        rows = {project: {} for project in self.projects}
        scopes = {}
        responses = set()
        for key, row in turns.items():
            cwd = row["cwd"]
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                continue
            if cwd not in scopes:
                try:
                    location = Path(cwd).resolve()
                    scopes[cwd] = next((project for project in self.projects if location.is_relative_to(project)), None)
                except (OSError, RuntimeError, ValueError):
                    scopes[cwd] = None
            if (project := scopes[cwd]) is None:
                continue
            measured = []
            for response, values in row["responses"].items():
                if response not in responses:
                    responses.add(response)
                    measured.append(values)
            if not row["responses"] and any(row["legacy"]):
                measured.append(row["legacy"])
            rows[project][key] = {
                **row, "requests": len(measured),
                **(dict(zip(TOKEN_FIELDS, map(sum, zip(*measured)))) if measured else {}),
            }
        return {project: summarize(records, "codex") for project, records in rows.items()}
