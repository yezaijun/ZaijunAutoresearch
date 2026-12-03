"""Read research records without changing the workspace."""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .exploration import TREE_FILE, curated_tree, progression_graph

LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\((<[^>\n]+>|[^\s)]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.+)$", re.M)
TEXT_SUFFIXES = {".md", ".txt", ".log", ".out", ".err", ".csv", ".tsv", ".json", ".jsonl"}
TEXT_LIMIT = 256 * 1024
NOTE_SOURCE_LABEL = re.compile(r"(?:稳定论文标识|实际阅读版本|正式页面|期刊页|版本化原文|开放原文|"
                               r"(?:arXiv )?开放稿(?: PDF)?|原文|出版页|DOI|PDF)", re.I)
PROGRESSION_LABELS = {
    "前序方案": (False, "protocol.md"), "上一轮方案": (False, "protocol.md"),
    "后续方案": (True, "protocol.md"), "下一轮方案": (True, "protocol.md"),
    "替代自": (False, "protocol.md"), "supersedes": (False, "protocol.md"),
    "前序实验": (False, "experiment.md"), "上一轮实验": (False, "experiment.md"),
    "后续实验": (True, "experiment.md"), "下一轮实验": (True, "experiment.md"),
    "previous protocol": (False, "protocol.md"), "next protocol": (True, "protocol.md"),
    "previous experiment": (False, "experiment.md"), "next experiment": (True, "experiment.md"),
}
PROGRESSION_FIELD = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(" + "|".join(PROGRESSION_LABELS) +
                               r")(?:\*\*)?[：:](?:\*\*)?[ \t]*(.+)$", re.I | re.M)


def read_text(path):
    try:
        with path.open("rb") as handle:
            data = handle.read(TEXT_LIMIT + 1)
    except OSError:
        return ""
    suffix = "\n\n[内容已截取前 256 KiB]" if len(data) > TEXT_LIMIT else ""
    return data[:TEXT_LIMIT].decode("utf-8", errors="replace") + suffix


def read_object(path):
    try:
        value = json.loads(read_text(path))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def recent_lines(path):
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            offset = max(0, size - TEXT_LIMIT)
            handle.seek(offset)
            if offset:
                handle.readline()
            return handle.read(TEXT_LIMIT).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def section(text, *titles, pattern=None):
    headings = list(HEADING.finditer(text))
    for i, heading in enumerate(headings):
        title = heading[2].strip()
        if title in titles or (pattern and re.fullmatch(pattern, title, re.I)):
            end = next((h.start() for h in headings[i + 1:] if len(h[1]) <= len(heading[1])), len(text))
            return text[heading.end():end].strip()
    return ""


def field(text, *names):
    pattern = r"^[ \t]*(?:[-*][ \t]*)?(?:\*\*)?(?:" + "|".join(map(re.escape, names)) + r")(?:\*\*)?[：:][ \t]*(?:\*\*)?[ \t]*(\S[^\n]*)"
    match = re.search(pattern, text, re.M)
    return match[1].strip().strip("*") if match else ""


def plain(text):
    return LINK.sub(r"\1", text).replace("**", "").replace("`", "").strip()


def short(text, limit=360):
    text = plain(re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0])
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def paper_title(text):
    if quoted := re.search(r"(?<!\*)\*([^*]+)\*(?!\*)|《([^》]+)》", text):
        return quoted[1] or quoted[2]
    title = plain(text).strip(" *。")
    if " · " in title:
        return title.split(" · ", 1)[1]
    if "。" in title:
        return title.split("。")[1].strip()
    fields = title.split("，")
    if len(fields) > 1 and ("等" in fields[0] or "、" in fields[0] or re.search(r"\d{4}", "，".join(fields[2:]))):
        return fields[1].strip()
    return title


def paper_key(url):
    parsed = urlsplit(url)
    host = parsed.netloc.lower().removeprefix("www.")
    path = unquote(parsed.path).rstrip("/")
    if host in {"arxiv.org", "export.arxiv.org"}:
        if match := re.fullmatch(r"/(?:abs|html|pdf)/(.+?)(?:v\d+)?(?:\.pdf)?", path):
            return "arxiv:" + match[1].lower()
    if host in {"doi.org", "dx.doi.org"}:
        if path.lower().startswith("/10.48550/arxiv."):
            return "arxiv:" + re.sub(r"v\d+$", "", path[16:].lower())
        return "doi:" + path.lstrip("/").lower()
    if host == "proceedings.mlr.press":
        if match := re.fullmatch(r"/(v\d+)/([^/.]+)(?:\.html|/\2\.pdf)", path):
            return f"pmlr:{match[1]}/{match[2]}"
    if host == "openreview.net" and path in {"/pdf", "/forum"}:
        return host + "/?" + parsed.query
    return host + path + ("?" + parsed.query if parsed.query else "")


def paper_links(matches):
    links = []
    for match in matches:
        label, url = match.groups()
        url = url.strip("<>")
        if url.startswith(("http://", "https://")):
            try:
                key = paper_key(url)
            except ValueError:
                continue
            links.append({"label": plain(label), "url": url, "key": key})
    return links


def named_link(label):
    if NOTE_SOURCE_LABEL.fullmatch(label) or re.fullmatch(r"(?:期刊|论文|全文|开放稿|阅览版本|会议版)(?:\s+§.*)?", label):
        return ""
    title = re.sub(r"[ \t]*(?:原文(?:摘要)?|全文|期刊页|开放稿)$", "", label).strip()
    if not title or re.fullmatch(r"[\w.-]+\s*等|(?:开放|正式|阅览|出版|稳定|实际|ICML |arXiv )?"
                                 r"(?:期刊|论文标识|论文|版本|原文|页面|原文或出版页|稿)(?:页)?(?:\s*§.*)?", title):
        return ""
    return paper_title(title)


def merge_papers(entries):
    """Group only by a recorded link identity, note path or exact normalized title."""
    lookup, papers = {}, {}
    for title, rank, links, note, source in entries:
        normalized = re.sub(r"[\W_]+", "", title.casefold())
        aliases = {("link", link["key"]) for link in links}
        if normalized:
            aliases.add(("title", normalized))
        if note:
            aliases.add(("note", note))
        previous = sorted({lookup[alias] for alias in aliases if alias in lookup})
        index = previous[0] if previous else len(lookup)
        paper = papers.setdefault(index, {"title": "", "rank": 0, "links": {}, "notes": {},
                                           "sources": {}, "aliases": set()})
        for other in previous[1:]:
            old = papers.pop(other)
            if old["rank"] > paper["rank"]:
                paper["title"], paper["rank"] = old["title"], old["rank"]
            for key in ("links", "notes", "sources", "aliases"):
                paper[key].update(old[key])
            aliases.update(old["aliases"])
        for alias in aliases:
            lookup[alias] = index
        paper["aliases"].update(aliases)
        if title and rank > paper["rank"]:
            paper["title"], paper["rank"] = title, rank
        for link in links:
            paper["links"].setdefault(link["url"], {"url": link["url"], "label": link["label"]})
        if note:
            paper["notes"].setdefault(note, None)
        if source:
            paper["sources"].setdefault(source["path"], source)
    return [{"title": item["title"], "links": list(item["links"].values()), "notes": list(item["notes"]),
             "sources": list(item["sources"].values())} for item in papers.values()]


def run_status(value):
    value = value.lower()
    for markers, status in (
        (r"待评价|待评估|trained", "awaiting"),
        (r"已评价|已评估|评价完成|完成.{0,10}核算|evaluated", "evaluated"),
        (r"失败|取消|超时|failed|cancelled|timeout", "failed"),
        (r"排队|已提交|提交中|pending|submitted|submitting", "queued"),
        (r"运行中|执行中|训练中|running", "running"),
        (r"已完成|已结束|completed|succeeded", "finished"),
        (r"计划|草案|尚未运行|planned", "planned"),
    ):
        if re.search(markers, value):
            return status
    return "unknown"


class Workspace:
    def __init__(self, project):
        self.project = Path(project).resolve()
        self.root = self.project / ".autoresearch"
        if not self.root.is_dir() or self.root.resolve() != self.root:
            raise ValueError("请选择含有 .autoresearch/ 的项目目录")
        self.sources = set()

    def file(self, path):
        if path.suffix.lower() not in TEXT_SUFFIXES or not Path(os.path.abspath(path)).is_relative_to(self.project):
            return None
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return None
        if not resolved.is_relative_to(self.project):
            return None
        hidden = (part for part in resolved.relative_to(self.project).parts if part.startswith("."))
        if any(part != ".autoresearch" for part in hidden):
            return None
        return resolved if resolved.suffix.lower() in TEXT_SUFFIXES and resolved.is_file() else None

    def source(self, path):
        path = self.file(path)
        if path is None:
            return None
        key = path.relative_to(self.project).as_posix()
        self.sources.add(key)
        return key

    def reference(self, directory, value, default_file=""):
        value = str(value).strip().strip("`<>")
        if not value:
            return None
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", value):
            return None
        target = directory / unquote(value.split("#", 1)[0])
        if default_file and target.is_dir():
            target /= default_file
        return self.source(target)

    def decision_reference(self, value, default_file=""):
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip().strip("`<>")
        decoded = unquote(value)
        if "\x00" in decoded:
            return None
        parts = Path(decoded).parts
        if parts[:1] == (".autoresearch",):
            return self.reference(self.project, value, default_file)
        return self.reference(self.root, value, default_file) or self.reference(self.project, value, default_file)

    def record_progressions(self, record, path, text):
        def target(value, name):
            key = self.decision_reference(value, name) if value.lstrip("`<").startswith(".autoresearch/") else (
                self.reference(path.parent, value, name) or self.decision_reference(value, name))
            return key if key and Path(key).name == name else None

        references = [(match[1].strip().casefold(), match[2]) for match in LINK.finditer(text)]
        for match in PROGRESSION_FIELD.finditer(text):
            values = [link[2] for link in LINK.finditer(match[2])] or [match[2].strip()]
            references.extend((match[1].casefold(), value) for value in values)

        edges = []
        for label, value in references:
            if label not in PROGRESSION_LABELS:
                continue
            forward, name = PROGRESSION_LABELS[label]
            if not (key := target(value, name)):
                continue
            origin, destination = (record, key) if forward else (key, record)
            edges.append((origin, destination, {"path": self.source(path), "label": label}))
        return edges

    def decision_records(self, protocols, experiments):
        path = self.root / "decisions.jsonl"
        experiment_index = {item["path"]: item for item in experiments}
        if not self.file(path):
            return []

        def record_key(value, category, name):
            if not isinstance(value, str) or not value.strip():
                return None
            parts = Path(unquote(value.strip().strip("`<>")).split("#", 1)[0]).parts
            if parts[:1] == (".autoresearch",):
                parts = parts[1:]
            if ".." in parts:
                return None
            if len(parts) > 1 and parts[0] == category:
                return f".autoresearch/{category}/{parts[1]}/{name}"
            if len(parts) == 1 and not Path(parts[0]).suffix:
                return f".autoresearch/{category}/{parts[0]}/{name}"
            return None

        decisions = {}
        for line in recent_lines(path):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or not isinstance(row.get("decision"), str) or not row["decision"].strip():
                continue
            identity = hashlib.sha256(line.encode()).hexdigest()[:16]
            refs = row.get("evidence") or row.get("sources") or []
            if not isinstance(refs, list):
                refs = [refs]
            refs = list(dict.fromkeys(value.strip() for value in refs if isinstance(value, str) and value.strip()))
            links = [{"reference": value, "path": self.decision_reference(value)} for value in refs]
            evidence_paths = [link["path"] or link["reference"] for link in links]
            experiment = row.get("experiment")
            protocol = row.get("protocol")
            exp_paths = [self.decision_reference(experiment, "experiment.md") or experiment, *evidence_paths]
            plan_paths = [self.decision_reference(protocol, "protocol.md") or protocol, *evidence_paths]
            linked_experiments = {key for value in exp_paths
                                  if (key := record_key(value, "experiments", "experiment.md")) in experiment_index}
            linked_protocols = {key for value in plan_paths
                                if (key := record_key(value, "protocols", "protocol.md")) in protocols}
            linked_protocols.update(experiment_index[key]["protocol"] for key in linked_experiments
                                    if experiment_index[key]["protocol"] in protocols)
            next_value = row.get("next_protocol")
            next_protocol = record_key(self.decision_reference(next_value, "protocol.md") or next_value, "protocols", "protocol.md")
            next_value = row.get("next_experiment")
            next_experiment = record_key(self.decision_reference(next_value, "experiment.md") or next_value, "experiments", "experiment.md")
            source_experiment = record_key(exp_paths[0], "experiments", "experiment.md")
            source_protocol = record_key(plan_paths[0], "protocols", "protocol.md")
            origin = source_experiment if source_experiment in experiment_index else (
                source_protocol if source_protocol in protocols else None)
            evidence = {"decision": identity}
            next_targets = ((next_protocol, protocols), (next_experiment, experiment_index))
            progression = [(origin, destination, evidence) for destination, known in next_targets
                           if origin and destination in known and destination != origin]
            decisions[identity] = {
                "id": identity, "text": row["decision"].strip(),
                "date": str(row.get("time") or row.get("at") or row.get("date") or ""),
                "phase": str(row.get("phase") or row.get("stage") or ""), "evidence": links,
                "observation": row.get("observation") or row.get("observations") or row.get("observed"),
                "reason": row.get("reason") or row.get("basis"),
                "protocols": sorted(linked_protocols), "experiments": sorted(linked_experiments),
                "next_protocol": next_protocol if next_protocol in protocols else None,
                "next_experiment": next_experiment if next_experiment in experiment_index else None,
                "_progression": progression,
                "next": short(str(row.get("next_action") or row.get("next") or "")),
                "owner": short(str(row.get("owner") or row.get("assignee") or ""), 80),
            }
        return list(reversed(decisions.values()))

    def links(self, path, text):
        results = []
        for match in LINK.finditer(text):
            label, target = match.groups()
            if target.startswith(("https://", "http://", "<https://", "<http://", "#")):
                continue
            key = self.reference(path.parent, target)
            if key or target.startswith(("/", "</")):
                link = {"label": plain(label), "path": key, "reference": target}
                if link not in results:
                    results.append(link)
        return results

    def paths(self, category, name):
        directory = self.root / category
        if directory.resolve() != directory or not directory.is_dir():
            return []
        return [path for path in sorted(directory.glob(f"*/{name}")) if self.file(path)]

    def read(self, path):
        return read_text(path) if self.file(path) else ""

    def tree_source(self, key):
        path = self.root / Path(key).relative_to(".autoresearch")
        if self.file(path) and path.resolve().is_relative_to(self.root):
            self.source(path)
            return self.read(path)
        return ""

    def record(self, path, text):
        heading = HEADING.search(text)
        return {
            "path": self.source(path),
            "title": plain(heading[2]) if heading else path.parent.name,
            "summary": short(section(text, "问题与价值", "问题、方法与预测", "问题", "任务", "研究问题")),
            "evidence": self.links(path, text),
        }

    def experiment(self, path, protocols, index_rows, reverse_links):
        text = self.read(path)
        item = self.record(path, text)
        analysis_path = self.source(path.with_name("analysis.md"))
        supplement = self.read(path.with_name("analysis.md")) if analysis_path else ""
        supplement_links = self.links(path, supplement)
        candidates = {link["path"] for link in item["evidence"] if link["path"] in protocols}
        protocol = None
        if not protocol:
            value = field(text, "方案路径", "方案", "实验方案", "Protocol", "Protocol path")
            for base in (path.parent, self.root, self.project):
                link = LINK.search(value)
                candidate = self.reference(base, link[2] if link else value, "protocol.md")
                if candidate in protocols:
                    protocol = candidate
                    break
        if not protocol and not candidates:
            candidates.update(link["path"] for link in supplement_links if link["path"] in protocols)
            candidates.update(link for link in index_rows.get(item["path"], []) if link in protocols)
        if not protocol:
            protocol = next(iter(candidates)) if len(candidates) == 1 else None
        related_protocols = sorted(set(reverse_links.get(item["path"], ())) | candidates)
        header = text.split("\n## ", 1)[0]
        stated = field(header, "状态与更新时间", "状态", "运行状态") or short("\n".join(header.splitlines()[1:]))
        evaluation = field(text, "评价状态")
        status = run_status(evaluation or stated)
        if status in {"unknown", "finished"} and section(text, "实际核算", "评价结果", "评估结果"):
            status = "evaluated"
        verdict_headings = r"(?:科学判定|结论|结果与判断|回顾性判别|conclusions?)(?:与(?:收尾|后续|下一步))?"
        analysis = section(text, "分析与决定", "结果分析", pattern=verdict_headings)
        conclusion = field(text, "科学判定", "结论", "Conclusion")
        conclusion_source = item["path"] if conclusion else None
        if not conclusion:
            conclusion = field(supplement, "科学判定", "结论", "Conclusion") or section(supplement, pattern=verdict_headings)
            if conclusion:
                conclusion_source = analysis_path
            else:
                conclusion, conclusion_source = section(text, pattern=verdict_headings), item["path"]
        next_headings = r"(?:当前会话的)?(?:下一步|下一轮(?:选择)?|后续行动|next steps?)(?:[：:].*)?"
        next_step = field(text, "下一步及理由", "下一步", "后续行动", "Next step") or section(text, pattern=next_headings)
        next_source = item["path"] if next_step else None
        if not next_step:
            next_step = field(supplement, "下一步", "后续行动", "Next step") or section(supplement, pattern=next_headings)
            next_source = analysis_path if next_step else None
        if analysis_path:
            item["evidence"].append({"label": "分析记录", "path": analysis_path, "reference": "analysis.md"})
        results_path = next((key for name in ("verified-results.json", "metrics.json") if (key := self.source(path.with_name(name)))), None)
        item.update(
            protocol=protocol, related_protocols=related_protocols, status=status, stated=short(stated, 150),
            evaluation=plain(evaluation), conclusion=short(conclusion) if not conclusion.lstrip().startswith("|") else "",
            conclusion_source=conclusion_source, has_analysis=bool(analysis or supplement or conclusion), analysis_path=analysis_path,
            results_path=results_path,
            next=short(next_step), next_source=next_source,
            owner=short(field(text, "接手人", "接手人或角色", "负责人") or field(supplement, "接手人", "接手人或角色", "负责人"), 80),
        )
        item["_progression"] = self.record_progressions(item["path"], path, text)
        if analysis_path:
            item["_progression"].extend(self.record_progressions(item["path"], path.with_name("analysis.md"), supplement))
        return item

    def literature(self):
        index = self.root / "literature.md"
        search_notes = sorted((self.root / "literature").rglob("*.md"))
        search_records = [index, *self.paths("protocols", "literature.md")]
        documents, entries, note_titles, other = [], [], {}, []
        for path in search_notes:
            if path.name != "notes.md" or not (key := self.source(path)):
                continue
            text = self.read(path)
            heading = HEADING.search(text)
            if heading:
                title = note_titles[key] = paper_title(heading[2])
                # Read citation lines, without turning incidental links in the body into aliases.
                links = paper_links(LINK.finditer(text))
                links = [link for link in links if NOTE_SOURCE_LABEL.fullmatch(link["label"])]
                entries.append((title, 4, links, key, None))
        for path in dict.fromkeys(search_records + search_notes):
            key = self.source(path)
            if not key:
                continue
            text = self.read(path)
            heading = HEADING.search(text)
            title = plain(heading[2]) if heading else path.stem
            document = {"title": title, "path": key}
            if path in search_notes and path.name == "notes.md":
                body = text[heading.end():] if heading else text
                takeaways = section(body, "与本研究的联系", "对本项目的启发", "与当前实验的关系")
                excerpt = plain(takeaways or body)
                document["excerpt"] = excerpt[:260].rstrip() + "…" if len(excerpt) > 260 else excerpt
            documents.append(document)
            if path not in search_records:
                continue
            topic = title
            title_table = False
            for line in text.splitlines():
                if match := HEADING.match(line):
                    topic = plain(match[2])
                cells = line.strip().split("|", 2)
                first_cell = cells[1].strip() if len(cells) > 1 and not cells[0] else ""
                if first_cell.casefold() in {"论文题目", "题名", "paper title"}:
                    title_table = True
                elif not first_cell:
                    title_table = False
                matches = list(LINK.finditer(line))
                links = paper_links(matches)
                if not links:
                    continue
                context = short(plain(line).strip(" -·|"), 235)
                source = {"path": key, "topic": topic, "context": context}
                tools = [link for link in links if urlsplit(link["url"]).netloc.lower() == "app.undermind.ai"
                         or re.search(r"专著|手册", link["label"])]
                other.extend({**link, **source} for link in tools)
                links = [link for link in links if link not in tools]
                if not links:
                    continue
                note = next((self.reference(path.parent, match[2]) for match in matches
                             if match[2].rstrip(">").endswith("/notes.md")), None)
                if title_table:
                    entries.append((plain(first_cell).strip("*"), 5, links, note, source))
                    continue
                if note in note_titles:
                    entries.append((note_titles[note], 4, links, note, source))
                    continue
                citations = [paper_title(citation) for citation in first_cell.split("；") if citation]
                if len(citations) == 1 and citations[0]:
                    entries.append((citations[0], 3, links, note, source))
                    continue
                for link in links:
                    label = named_link(link["label"])
                    terms = re.findall(r"[a-zA-Z]{4,}", label)
                    matching = [name for name in citations if any(re.search(r"\b" + term + r"\b", name, re.I) for term in terms)]
                    name = matching[0] if len(matching) == 1 else label
                    if name:
                        entries.append((name, 3 if matching else 2, [link], note, source))
                    else:
                        entries.append(("", 0, [link], note, source))
        grouped = merge_papers(entries)
        for paper in grouped:
            if not paper["title"]:
                other.extend({**link, **paper["sources"][0]} for link in paper["links"])
        return {"documents": documents, "papers": [paper for paper in grouped if paper["title"]], "other": other}

    def job(self, path, experiment):
        receipt = read_object(path)
        job_id = str(receipt.get("job_id") or "")
        cluster = str(receipt.get("cluster") or "")
        if not re.fullmatch(r"\d+(?:_\d+)?(?:\+\d+)?", job_id) or (cluster and not re.fullmatch(r"[\w.-]+", cluster)):
            return None
        event_path = path.with_name("completion.json")
        event = read_object(event_path) if self.file(event_path) else {}
        if (str(event.get("job_id")) != job_id or (event.get("cluster") or "") not in ("", cluster)
                or (receipt.get("job_name") and event.get("job_name") != receipt["job_name"])):
            event = {}
        dependency = receipt.get("dependency")
        if not isinstance(dependency, dict):
            dependency = {}
        return {
            "key": f"{cluster}/{job_id}", "id": job_id, "cluster": cluster,
            "name": str(receipt.get("job_name") or ""), "role": short(str(receipt.get("role") or ""), 40),
            "experiments": [experiment], "receipt": self.source(path),
            "completion": self.source(event_path) if event else None,
            "recorded_status": event.get("status", receipt.get("status", "unknown")),
            "recorded_state": event.get("state"), "observed_at": event.get("recorded_at"),
            "dependency": f"{dependency.get('cluster') or cluster}/{dependency['job_id']}" if dependency.get("job_id") else None,
            "condition": dependency.get("condition"),
        }

    def snapshot(self):
        index = self.root / "index.md"
        overview = self.record(index, self.read(index))
        if not overview["path"] or overview["title"] in {"项目研究记录", "研究记录", "研究索引"}:
            overview["title"] = self.project.name
        state_path = self.root / "state.json"
        state = read_object(state_path) if self.file(state_path) else {}
        brief = next((l["path"] for l in overview["evidence"] if l["path"] and l["path"].endswith(".md")
                      and any(x in l["label"] for x in ("研究任务", "当前任务", "任务书", "任务定义"))), None)
        brief = brief or self.source(self.root / "brief.md") or self.reference(self.root, state.get("task") or "")
        task_text = self.read(self.project / brief) if brief else ""
        task = self.record(self.project / brief, task_text) if brief else {"path": None, "summary": ""}
        task["criteria"] = short(section(task_text, "证据与完成条件", "验收条件", "完成条件"))
        protocol_paths = self.paths("protocols", "protocol.md")
        protocols = {}
        for path in protocol_paths:
            text = self.read(path)
            record = self.record(path, text)
            if record["path"]:
                record["criteria"] = short(field(text, "通过标准", "结果判据", "验收条件") or
                                           section(text, "通过标准", "结果判据", "验收条件", "材料与评价规则"))
                record["_progression"] = self.record_progressions(record["path"], path, text)
                protocols[record["path"]] = record
        index_rows = {}
        for line in self.read(self.root / "experiments/index.md").splitlines():
            links = [self.reference(self.root / "experiments", match[2]) for match in LINK.finditer(line)]
            exp = next((link for link in links if link and link.endswith("/experiment.md")), None)
            if exp:
                index_rows[exp] = links
        reverse_links = {}
        for key, protocol in protocols.items():
            for link in protocol["evidence"]:
                if link["path"] and link["path"].endswith("/experiment.md"):
                    reverse_links.setdefault(link["path"], set()).add(key)
        experiments = [self.experiment(path, protocols, index_rows, reverse_links) for path in self.paths("experiments", "experiment.md")]
        jobs = {}
        for exp in experiments:
            if not exp["path"]:
                continue
            directory = (self.project / exp["path"]).parent
            for receipt in sorted(directory.rglob("submission.json")):
                if not self.file(receipt) or not (job := self.job(receipt, exp["path"])):
                    continue
                existing = jobs.setdefault(job["key"], job)
                if existing["name"] != job["name"]:
                    existing["conflict"] = True
                if exp["path"] not in existing["experiments"]:
                    existing["experiments"].append(exp["path"])
        decisions = self.decision_records(protocols, experiments)
        candidates = [edge for record in [*protocols.values(), *experiments, *decisions] for edge in record.pop("_progression")]
        exploration = progression_graph(set(protocols) | {item["path"] for item in experiments}, candidates)
        tree_path = self.root / TREE_FILE
        if self.file(tree_path) and tree_path.resolve().is_relative_to(self.root):
            records = {item["path"]: item for item in [*protocols.values(), *experiments]}
            try:
                exploration["curated"] = curated_tree(read_object(tree_path), records, decisions, self.tree_source)
                exploration["tree_source"] = self.source(tree_path)
            except ValueError as exc:
                exploration["tree_error"] = str(exc)
        navigation = []
        for label, relative in (("研究索引", "index.md"), ("方案索引", "protocols/index.md"),
                                ("实验索引", "experiments/index.md"), ("文献库", "literature.md"),
                                ("长期认识", "understanding.md"), ("研究记忆", "memory/index.md"),
                                ("报告索引", "reports/index.md"), ("决策原文", "decisions.jsonl")):
            if key := self.source(self.root / relative):
                navigation.append({"label": label, "path": key})
        focus = self.reference(self.root, state.get("experiment") or "", "experiment.md")
        focus_protocol = self.reference(self.root, state.get("protocol") or state.get("scheme") or "", "protocol.md")
        return {
            "title": overview["title"], "task": task, "protocols": list(protocols.values()), "experiments": experiments,
            "jobs": list(jobs.values()), "decisions": decisions, "exploration": exploration, "navigation": navigation,
            "literature": self.literature(),
            "state": {"path": self.source(state_path), "experiment": focus, "protocol": focus_protocol,
                      "phase": state.get("phase"), "observed_at": state.get("observed_at") or state.get("updated_at"),
                      "next": state.get("next_action"), "stop": state.get("stop_requested") is True},
            "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
