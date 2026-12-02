import re
from pathlib import Path

ID = r"[A-Za-z]+\d+[a-z]?"


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_plan(text):
    lines = text.splitlines()
    tasks, errors, cols = [], [], None
    for i, l in enumerate(lines):
        if l.lstrip().startswith("|") and cols is None:
            h = [c.lower() for c in _cells(l)]
            if "id" in h and any("depends" in c for c in h):
                cols = h
                for r in lines[i + 2:]:
                    if not r.lstrip().startswith("|"):
                        break
                    c = _cells(r)
                    if len(c) < len(cols) or not re.fullmatch(ID, c[0]):
                        continue
                    d = dict(zip(cols, c))
                    deps = [x for x in re.split(r"[,\s]+", d.get("depends on", "")) if x and x != "-"]
                    tasks.append({"id": c[0], "title": d.get("title", ""), "model": d.get("model", ""),
                                  "effort": d.get("effort", ""), "deps": deps, "body": ""})
                break
    ids = {t["id"] for t in tasks}
    for t in tasks:
        errors += [f"{d} unknown" for d in t["deps"] if d not in ids and f"{d} unknown" not in errors]
        m = re.search(rf"^###[ \t]+{re.escape(t['id'])}[ \t]*:.*\n?((?:(?!#{{2,3}} ).*\n?)*)", text, re.M)
        t["body"] = m.group(1).strip() if m else ""
    return {"tasks": tasks, "errors": errors}


def _summary(ti):
    for k in ("command", "file_path", "pattern", "description", "path", "url", "query", "message", "prompt"):
        if isinstance(ti.get(k), str):
            return ti[k][:200]
    return ""


def _find_task(ids, *texts):
    """Rule 1: ID prefix of description, then ID as a word in description, then in first prompt line."""
    m = re.match(rf"\s*({ID})\s*[:\-\s]", texts[0])
    if m and m.group(1) in ids:
        return m.group(1)
    for t in (texts[0], texts[1].strip().split("\n")[0] if texts[1].strip() else ""):
        for w in re.findall(rf"\b{ID}\b", t):
            if w in ids:
                return w
    return None


# fields that belong to the agent (not the Agent tool call); swapped when the heuristic join was wrong
_AGENT = ("agent_id", "ended", "result", "transcript", "activity", "pending_permission", "_hb", "stops")


class State:
    def __init__(self, plan_path=None):
        self.id = self.cwd = self.last_ts = None
        self.plan_path, self._plan = plan_path, (None, None)
        self.main = "idle"
        self.runs = {}      # tool_use_id -> run, insertion order = start order
        self.agents = {}    # agent_id -> tool_use_id
        self.accepted = set()

    def _run(self, key, ti, ts):
        if key not in self.runs:
            self.runs[key] = {"task": None, "description": ti.get("description", ""), "subagent_type": ti.get("subagent_type") or "general-purpose",
                              "model": ti.get("model"), "prompt": ti.get("prompt", ""), "agent_id": None, "started": ts, "ended": None,
                              "status": "running", "result": None, "block_reason": None, "unverified": False, "tokens": None,
                              "duration_ms": None, "tool_uses": None, "transcript": None, "activity": [],
                              "pending_permission": None, "_hb": False, "stops": 0, "_failed": False}
        return self.runs[key]

    def apply(self, ev):
        self.id = ev.get("session_id", self.id)
        self.cwd = ev.get("cwd", self.cwd)
        ts = ev.get("ts") or ev.get("_ts") or self.last_ts
        self.last_ts = ts
        name, tool, aid = ev.get("hook_event_name"), ev.get("tool_name"), ev.get("agent_id")
        ti, key = ev.get("tool_input") or {}, ev.get("tool_use_id")
        resp = ev.get("tool_response") if isinstance(ev.get("tool_response"), dict) else {}
        if not aid:  # rule 13
            self.main = {"UserPromptSubmit": "working", "PreToolUse": "working", "Stop": "idle", "SessionEnd": "ended"}.get(name, self.main)
        if name in ("SessionEnd", "StopFailure") and not aid:  # rule 9
            for r in self.runs.values():
                if r["ended"] is None:
                    r["_failed"], r["ended"] = True, ts
        if name == "TaskCompleted":  # rule 12
            m = re.match(rf"\s*({ID})\s*[:\-\s]", ev.get("task_subject") or "")
            if m:
                self.accepted.add(m.group(1))
        if tool == "Agent" and key:
            r = self._run(key, ti, ts)  # rule 1 (Post also creates, in case Pre was missed)
            if name == "PostToolUse":  # rule 8
                if resp.get("agentId"):
                    a, ok = resp["agentId"], self.agents.get(resp["agentId"])
                    if ok not in (None, key):  # heuristic join was wrong: swap agent state with the other run
                        o = self.runs[ok]
                        for f in _AGENT:
                            o[f], r[f] = r[f], o[f]
                        if o["agent_id"]:
                            self.agents[o["agent_id"]] = ok
                    r["agent_id"], self.agents[a] = a, key
                r["tokens"], r["duration_ms"], r["tool_uses"] = resp.get("totalTokens"), resp.get("totalDurationMs"), resp.get("totalToolUseCount")
                r["model"] = r["model"] or resp.get("resolvedModel")
                txt = "\n".join(c.get("text", "") for c in resp.get("content") or [] if isinstance(c, dict))
                r["result"] = r["result"] or re.sub(r"<tools-used-before-summary>.*?</tools-used-before-summary>\s*", "", txt, flags=re.S) or None
                r["pending_permission"] = None
                if resp.get("status") == "async_launched":
                    pass  # stays running until SubagentStop
                elif resp.get("status", "completed") != "completed":
                    r["_failed"], r["ended"] = True, r["ended"] or ts
                elif r["ended"] is None:
                    r["ended"] = ts
            elif name == "PostToolUseFailure":
                r["_failed"], r["ended"] = True, ts
        if name == "SubagentStart":  # rule 2
            k = self.agents.get(aid)
            if k is None:
                k = next((k for k, r in self.runs.items() if r["agent_id"] is None and r["ended"] is None
                          and r["subagent_type"] == ev.get("agent_type")), None)
            if k is None:  # no Pre seen: unplanned run keyed by agent id
                k = "agent:" + aid
                self._run(k, {"subagent_type": ev.get("agent_type")}, ts)
            r = self.runs[k]
            r["agent_id"], self.agents[aid] = aid, k
            r["ended"], r["_hb"] = None, False  # SendMessage follow-up restarts the agent
            return
        r = self.runs.get(self.agents.get(aid)) if aid else None
        if r is None:
            return
        if name == "PreToolUse":  # rules 3, 5, 6
            r["pending_permission"] = None
            r["activity"] = (r["activity"] + [{"ts": ts, "tool": tool, "summary": _summary(ti)}])[-20:]
            if tool == "SubagentHandback":
                r["result"], r["_hb"] = ti.get("message"), True
        elif name == "PostToolUse":
            r["pending_permission"] = None
        elif name == "PermissionRequest" or (name == "Notification" and ev.get("notification_type") == "permission_prompt"):  # rule 4
            r["pending_permission"] = {"tool": tool, "summary": _summary(ti) or (ev.get("message") or "")[:200]}
        elif name == "SubagentStop":  # rule 7
            r["pending_permission"], r["ended"], r["stops"] = None, ts, r["stops"] + 1
            r["transcript"] = ev.get("agent_transcript_path") or r["transcript"]
            if not r["_hb"] and ev.get("last_assistant_message"):
                r["result"] = ev["last_assistant_message"]

    def _status(self, r):  # rules 9, 10
        r["block_reason"], r["unverified"] = None, False
        if r["_failed"]:
            return "failed"
        if r["ended"] is None:
            return "blocked_perm" if r["pending_permission"] else "running"
        first = next((l for l in (r["result"] or "").splitlines() if l.strip()), "")
        first = re.sub(r"[*#>`]", "", first).strip()
        if re.match(r"STATUS:\s*DONE", first, re.I):
            return "done"
        m = re.match(r"STATUS:\s*BLOCKED:?\s*(.*)", first, re.I)
        if m:
            r["block_reason"] = m.group(1)
            return "blocked_self"
        r["unverified"] = True
        return "done"

    def _load_plan(self):
        path = self.plan_path or (Path(self.cwd) / "ROADMAP/PLAN.md" if self.cwd else None)
        try:
            st = Path(path).stat()
        except (OSError, TypeError):
            return None
        if self._plan[0] != (str(path), st.st_mtime_ns):
            self._plan = ((str(path), st.st_mtime_ns), {"path": str(path), **parse_plan(Path(path).read_text())})
        return self._plan[1]

    def snapshot(self):
        plan = self._load_plan()
        ids = {t["id"] for t in plan["tasks"]} if plan else set()
        runs, by_task = {}, {}
        for k, r in self.runs.items():
            r["status"] = self._status(r)
            r["task"] = _find_task(ids, r["description"], r["prompt"] or "") if ids else None
            runs[k] = {f: v for f, v in r.items() if not f.startswith("_") and f != "stops"}
            if r["task"]:
                by_task.setdefault(r["task"], []).append(k)
        tasks = {}
        for t in plan["tasks"] if plan else []:
            ks = by_task.get(t["id"], [])
            last = runs[ks[-1]] if ks else None
            tasks[t["id"]] = {"status": last["status"] if last else "pending", "ready": False, "accepted": t["id"] in self.accepted,
                              "unverified": bool(last and last["unverified"]), "runs": ks,
                              "block_reason": last["block_reason"] if last else None}
        for t in plan["tasks"] if plan else []:  # rule 11
            x = tasks[t["id"]]
            if x["status"] == "pending":
                wait = [d for d in t["deps"] if tasks.get(d, {}).get("status") != "done"]
                x["ready"], x["block_reason"] = not wait, ("waiting on " + ", ".join(wait)) if wait else None
        return {"session": {"id": self.id, "cwd": self.cwd, "last_ts": self.last_ts, "main_state": self.main},
                "plan": plan, "tasks": tasks, "runs": runs}
