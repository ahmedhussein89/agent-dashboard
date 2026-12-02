import json, os, tempfile, unittest
from pathlib import Path
from dashboard_state import parse_plan, State

TXT = (Path(__file__).parent / "fixtures/PLAN.sample.md").read_text()


class T(unittest.TestCase):
    def setUp(self):
        self.p = parse_plan(TXT)
        self.t = {t["id"]: t for t in self.p["tasks"]}

    def test_tasks(self):
        self.assertEqual(list(self.t), ["T1", "T2", "T3", "T4"])
        self.assertEqual(self.t["T4"]["model"], "opus")

    def test_deps(self):
        self.assertEqual(self.t["T1"]["deps"], [])
        self.assertEqual(self.t["T4"]["deps"], ["T2", "T3", "T9"])

    def test_body(self):
        self.assertEqual(self.t["T1"]["body"], "Goal: capture payloads.\nDone when: fixture exists.")

    def test_errors(self):
        self.assertEqual(self.p["errors"], ["T9 unknown"])

    def test_missing_body(self):
        self.assertEqual(self.t["T2"]["body"], "")
        self.assertEqual(self.t["T3"]["body"], "")

    def test_spaces(self):
        p = parse_plan("|  ID | Title | Depends on |\n|--|--|--|\n|  A1  |  x  |  -  |\n|B2|y|  A1 ,  A1b |\n")
        self.assertEqual([t["deps"] for t in p["tasks"]], [[], ["A1", "A1b"]])
        self.assertEqual(p["errors"], ["A1b unknown"])

    def test_state(self):
        s = State()
        s.apply({"session_id": "s", "cwd": "/x", "ts": 1.5})
        sn = s.snapshot()
        self.assertEqual((sn["session"]["id"], sn["session"]["cwd"], sn["session"]["last_ts"]), ("s", "/x", 1.5))
        self.assertEqual((sn["tasks"], sn["runs"], sn["plan"]), ({}, {}, None))


PLAN = "| ID | Title | Model | Effort | Depends on |\n|--|--|--|--|--|\n| T1 | a | x | low | - |\n| T2 | b | x | low | T1 |\n| T3 | c | x | low | T1, T2 |\n"
FX = [json.loads(l) for l in dict.fromkeys((Path(__file__).parent / "fixtures/spike.jsonl").read_text().splitlines())]


def fx(sid):  # fixture events of one session in time order (the appended async event is out of order)
    return sorted((e for e in FX if e["session_id"].startswith(sid)), key=lambda e: e["_ts"])


def ev(name, n=[0], **kw):
    n[0] += 1
    return {"session_id": "s", "cwd": "/nowhere", "ts": n[0], "hook_event_name": name, **kw}


def agent(tid, desc, typ="general-purpose", **kw):
    return ev("PreToolUse", tool_name="Agent", tool_use_id=tid, tool_input={"description": desc, "prompt": "p", "subagent_type": typ, **kw})


class Reducer(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.pp = Path(self.d) / "PLAN.md"
        self.pp.write_text(PLAN)

    def run_(self, events):
        s = State(self.pp)
        for e in events:
            s.apply(e)
        return s.snapshot()

    def test_fixture_foreground_run(self):
        evs = fx("63a0dd")[:15]
        self.assertEqual(evs[-1]["hook_event_name"], "SessionEnd")
        s = State(self.pp)
        for e in evs[:7]:  # up to the PermissionRequest
            s.apply(e)
        sn = s.snapshot()
        self.assertEqual(sn["tasks"]["T1"]["status"], "blocked_perm")
        self.assertEqual(sn["runs"]["toolu_01E6MzLvk8vWpRbC5cDcACtB"]["pending_permission"]["summary"], "wc -l /etc/hostname")
        s.apply(evs[7])  # next PreToolUse clears it
        self.assertEqual(s.snapshot()["tasks"]["T1"]["status"], "running")
        for e in evs[8:]:
            s.apply(e)
        sn = s.snapshot()
        r = sn["runs"]["toolu_01E6MzLvk8vWpRbC5cDcACtB"]
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["tasks"]["T1"]["unverified"], r["task"]), ("done", True, "T1"))
        self.assertEqual((r["agent_id"], r["tokens"], r["duration_ms"], r["tool_uses"], r["pending_permission"]), ("a97c4284f31dd7b8d", 23323, 7957, 2, None))
        self.assertEqual([a["tool"] for a in r["activity"]], ["Bash", "Read"])
        self.assertTrue(r["transcript"].endswith("agent-a97c4284f31dd7b8d.jsonl"))
        self.assertEqual((sn["session"]["main_state"], sn["tasks"]["T2"]["ready"], sn["tasks"]["T2"]["block_reason"]), ("ended", True, None))
        self.assertEqual(sn["tasks"]["T3"]["block_reason"], "waiting on T2")

    def test_fixture_async_handback(self):
        evs = fx("9a2864")  # async Post (no Pre, no SubagentStart in fixture), then handback Pre/Post
        self.assertEqual(evs[0]["tool_response"]["status"], "async_launched")
        sn = self.run_(evs)
        r = sn["runs"]["toolu_0115mcyu9HVH38pvhaDCCfkP"]
        self.assertEqual((r["status"], r["agent_id"], r["task"], r["result"]), ("running", "ab8993f32a2def6e8", "T1", "STATUS: DONE\n9 ROADMAP/PLAN.md"))
        stop = ev("SubagentStop", agent_id="ab8993f32a2def6e8", last_assistant_message="other text", agent_transcript_path="/t")
        sn = self.run_(evs + [stop])
        r = sn["runs"]["toolu_0115mcyu9HVH38pvhaDCCfkP"]
        self.assertEqual((r["status"], r["unverified"], r["result"]), ("done", False, "STATUS: DONE\n9 ROADMAP/PLAN.md"))
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["tasks"]["T2"]["ready"]), ("done", True))

    def test_fixture_accepted(self):
        sn = self.run_(fx("0c3285"))
        self.assertEqual((sn["tasks"]["T1"]["accepted"], sn["tasks"]["T2"]["accepted"]), (True, False))

    def test_handback_beats_post_content(self):
        sn = self.run_([agent("u1", "T1: x"), ev("SubagentStart", agent_id="a1", agent_type="general-purpose"),
                        ev("PreToolUse", agent_id="a1", tool_name="SubagentHandback", tool_input={"message": "STATUS: DONE\nreal"}),
                        ev("SubagentStop", agent_id="a1", last_assistant_message="stop msg"),
                        ev("PostToolUse", tool_name="Agent", tool_use_id="u1", tool_input={}, tool_response={"status": "completed", "agentId": "a1", "content": [{"type": "text", "text": "post"}]})])
        self.assertEqual(sn["runs"]["u1"]["result"], "STATUS: DONE\nreal")
        self.assertEqual(sn["tasks"]["T1"]["status"], "done")

    def test_blocked_self(self):
        sn = self.run_([agent("u1", "T1: x"), ev("SubagentStart", agent_id="a1", agent_type="general-purpose"),
                        ev("SubagentStop", agent_id="a1", last_assistant_message="**STATUS: BLOCKED: x**\nmore")])
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["tasks"]["T1"]["block_reason"], sn["tasks"]["T2"]["ready"]), ("blocked_self", "x", False))

    def test_parallel_same_type_join_corrected_by_post(self):
        sn = self.run_([agent("uA", "T1: a"), agent("uB", "T2: b"),
                        ev("SubagentStart", agent_id="a2", agent_type="general-purpose"),  # really B's, heuristic binds it to A
                        ev("PreToolUse", agent_id="a2", tool_name="Read", tool_input={"file_path": "/f"}),
                        ev("SubagentStart", agent_id="a1", agent_type="general-purpose"),
                        ev("SubagentStop", agent_id="a2", last_assistant_message="STATUS: DONE"),
                        ev("PostToolUse", tool_name="Agent", tool_use_id="uB", tool_input={}, tool_response={"status": "completed", "agentId": "a2"})])
        a, b = sn["runs"]["uA"], sn["runs"]["uB"]
        self.assertEqual((a["agent_id"], a["status"], a["activity"]), ("a1", "running", []))
        self.assertEqual((b["agent_id"], b["status"], [x["tool"] for x in b["activity"]]), ("a2", "done", ["Read"]))

    def test_sendmessage_restart(self):
        evs = [agent("u1", "T1: x"), ev("SubagentStart", agent_id="a1", agent_type="general-purpose"),
               ev("SubagentStop", agent_id="a1", last_assistant_message="STATUS: BLOCKED: first")]
        self.assertEqual(self.run_(evs)["tasks"]["T1"]["status"], "blocked_self")
        evs.append(ev("SubagentStart", agent_id="a1", agent_type="general-purpose"))
        self.assertEqual(self.run_(evs)["tasks"]["T1"]["status"], "running")
        evs.append(ev("SubagentStop", agent_id="a1", last_assistant_message="STATUS: DONE"))
        sn = self.run_(evs)
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["tasks"]["T1"]["runs"]), ("done", ["u1"]))

    def test_failure_and_session_end(self):
        sn = self.run_([agent("u1", "T1: x"), ev("PostToolUseFailure", tool_name="Agent", tool_use_id="u1", tool_input={}),
                        agent("u2", "T2: y"), ev("SessionEnd")])
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["tasks"]["T2"]["status"]), ("failed", "failed"))

    def test_notification_permission(self):
        evs = [agent("u1", "T1: x"), ev("SubagentStart", agent_id="a1", agent_type="general-purpose"),
               ev("Notification", agent_id="a1", notification_type="permission_prompt", message="needs ok")]
        sn = self.run_(evs)
        self.assertEqual((sn["tasks"]["T1"]["status"], sn["runs"]["u1"]["pending_permission"]["summary"]), ("blocked_perm", "needs ok"))
        self.assertEqual(self.run_(evs + [ev("Stop", agent_id="a1"), ev("PostToolUse", agent_id="a1", tool_name="Bash")])["tasks"]["T1"]["status"], "running")

    def test_unplanned_task_fallbacks_and_activity_cap(self):
        evs = [agent("u1", "do stuff"), agent("u2", "review T3 output"), ev("SubagentStart", agent_id="a1", agent_type="general-purpose")]
        evs += [ev("PreToolUse", agent_id="a1", tool_name="Read", tool_input={"file_path": f"/{i}"}) for i in range(25)]
        sn = self.run_(evs)
        self.assertEqual((sn["runs"]["u1"]["task"], sn["runs"]["u2"]["task"]), (None, "T3"))
        self.assertEqual((len(sn["runs"]["u1"]["activity"]), sn["runs"]["u1"]["activity"][0]["summary"]), (20, "/5"))

    def test_plan_reload_on_mtime(self):
        s = State(self.pp)
        s.apply(ev("UserPromptSubmit"))
        self.assertEqual(len(s.snapshot()["plan"]["tasks"]), 3)
        self.pp.write_text(PLAN + "| T4 | d | x | low | - |\n")
        os.utime(self.pp, ns=(1, 1))
        self.assertEqual(len(s.snapshot()["plan"]["tasks"]), 4)


if __name__ == "__main__":
    unittest.main()


class ServerSmoke(unittest.TestCase):
    def test_server(self):
        import json, tempfile, threading, urllib.error, urllib.request
        from server import App, make_server
        db = Path(tempfile.mkdtemp()) / "e.db"

        def run():
            app = App(db)
            srv = make_server(app, 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return app, srv, f"http://127.0.0.1:{srv.server_port}"

        def req(url, data=None, host=None, ct="application/json"):
            r = urllib.request.Request(url, data, {"Content-Type": ct, **({"Host": host} if host else {})})
            return urllib.request.urlopen(r)

        app, srv, u = run()
        with self.assertRaises(urllib.error.HTTPError) as c:
            req(u + "/snapshot", host="evil.com")
        self.assertEqual(c.exception.code, 403)
        req(u + "/").close()  # index.html now exists, so GET / is 200
        req(u + "/event", json.dumps({"session_id": "s", "cwd": "/x", "_ts": 1.5, "hook_event_name": "X"}).encode())
        self.assertEqual(app.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        with req(u + "/events") as r:
            line = r.readline()
        self.assertTrue(line.startswith(b"data: "))
        snap = json.loads(line[6:])
        self.assertEqual(snap["session"]["id"], "s")
        srv.shutdown(); srv.server_close()
        app2, srv2, u2 = run()
        self.assertEqual(json.load(req(u2 + "/snapshot")), snap)
        srv2.shutdown(); srv2.server_close()


class InterleavedSessions(unittest.TestCase):
    def test_no_reset(self):
        import tempfile
        from server import App
        app = App(Path(tempfile.mkdtemp()) / "e.db")
        e = lambda s, n: app.add({"session_id": s, "hook_event_name": "UserPromptSubmit", "prompt": n})
        e("A", 1); e("B", 1); e("A", 2)
        self.assertEqual(app.state.id, "A")
        self.assertEqual(len(app.states), 2)
