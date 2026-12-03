"""Build the progression graph from explicitly recorded relationships."""

from collections import defaultdict, deque
from pathlib import Path


TREE_FILE = "exploration-tree.json"


def curated_tree(document, records, decisions, read_source):
    """Normalize a saved tree and verify every edge's evidence against its source."""
    def check(condition, message):
        if not condition:
            raise ValueError(message)

    def label(value, limit):
        check(isinstance(value, str) and len(value.strip()) <= limit, "树中的文字字段无效")
        return value.strip()

    check(isinstance(document, dict) and document.get("version") == 1, "不支持的探索树格式")
    title = label(document.get("title"), 120)
    summary = label(document.get("summary", ""), 360)
    check(bool(title), "缺少研究问题")
    raw_directions = document.get("directions")
    check(isinstance(raw_directions, list) and 0 < len(raw_directions) <= 30, "没有可展示的研究方向")
    by_id = {item["id"]: item for item in decisions}
    directions, seen = [], set()
    for direction in raw_directions:
        check(isinstance(direction, dict), "方向格式无效")
        heading = label(direction.get("title"), 80)
        check(bool(heading) and heading not in seen, "方向题目缺失或重复")
        seen.add(heading)
        description = label(direction.get("summary", ""), 240)
        nodes, raw_edges = direction.get("nodes"), direction.get("edges", [])
        check(isinstance(nodes, list) and 0 < len(nodes) <= 120, "方向中的节点无效")
        check(isinstance(raw_edges, list) and len(raw_edges) <= 240, "递进关系格式无效")
        normalized = {}
        for node in nodes:
            check(isinstance(node, dict) and isinstance(node.get("path"), str), "节点必须引用方案或实验")
            path = node["path"]
            check(path in records and path not in normalized, "节点引用了不存在或重复的条目")
            decision_id = label(node.get("decision", ""), 32)
            event = by_id.get(decision_id)
            date = event["date"] if event and (path in event["experiments"] or path in event["protocols"]) else ""
            normalized[path] = {"path": path, "title": label(node.get("title", ""), 120) or records[path]["title"], "date": date}
        candidates = []
        for edge in raw_edges:
            check(isinstance(edge, dict), "递进关系格式无效")
            start, end, evidence = edge.get("from"), edge.get("to"), edge.get("evidence")
            check(isinstance(start, str) and isinstance(end, str) and start in normalized and end in normalized and start != end,
                  "递进关系必须连接该方向内的不同记录")
            check(isinstance(evidence, list) and 0 < len(evidence) <= 8, "递进关系缺少可核对证据")
            linked = set()
            for item in evidence:
                check(isinstance(item, dict), "递进证据格式无效")
                kind = item.get("kind")
                ref, quote = label(item.get("ref"), 600), label(item.get("quote"), 360)
                check(len(quote) >= 6, "递进证据缺少原文摘录")
                if kind == "decision":
                    decision = by_id.get(ref)
                    check(bool(decision) and quote in decision["text"], "决策摘录无法从原记录核验")
                    linked.update([*decision["experiments"], *decision["protocols"], decision.get("next_experiment"), decision.get("next_protocol")])
                    proof = {"decision": ref}
                else:
                    parts = Path(ref).parts
                    check(kind == "document" and parts[:1] == (".autoresearch",) and ".." not in parts and "\x00" not in ref and ref.endswith(".md"),
                          "文件引用必须指向研究记录")
                    text = read_source(ref)
                    check(quote in text, "文件摘录无法从原记录核验")
                    linked.update(path for path in (start, end)
                                  if Path(ref).parent == Path(path).parent or Path(path).parent.name in text)
                    proof = {"path": ref}
                candidates.append((start, end, dict(proof, quote=quote)))
            check({start, end}.issubset(linked), "递进证据须能定位前后两个条目")
        graph = progression_graph(normalized, candidates)
        check(not graph["conflicts"], "递进关系形成循环")
        directions.append({"title": heading, "summary": description, "nodes": list(normalized.values()), **graph})
    return {"title": title, "summary": summary, "directions": directions}


def progression_graph(records, candidates):
    edges = {}
    adjacency = defaultdict(set)
    for start, end, source in candidates:
        if start not in records or end not in records:
            continue
        evidence = edges.setdefault((start, end), [])
        if source not in evidence:
            evidence.append(source)
        adjacency[start].add(end)

    def closes_cycle(start, end):
        pending, seen = [end], {end}
        while pending:
            node = pending.pop()
            if node == start:
                return True
            following = adjacency[node] - seen
            seen.update(following)
            pending.extend(following)
        return False

    verified, conflicts = [], []
    following, inbound = defaultdict(list), defaultdict(int)
    for (start, end), evidence in edges.items():
        edge = {"from": start, "to": end, "evidence": evidence}
        if closes_cycle(start, end):
            conflicts.append(edge)
        else:
            verified.append(edge)
            following[start].append(end)
            inbound[end] += 1

    levels = {}
    queue = deque(node for node in following if not inbound[node])
    while queue:
        node = queue.popleft()
        depth = levels.setdefault(node, 1)
        for child in following[node]:
            levels[child] = max(levels.get(child, 1), depth + 1)
            inbound[child] -= 1
            if not inbound[child]:
                queue.append(child)
    return {"edges": verified, "conflicts": conflicts, "levels": levels, "depth": max(levels.values(), default=None)}
