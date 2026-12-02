import argparse, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from dashboard_state import State, parse_plan

SCHEMA = """CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, ts REAL, session_id TEXT, agent_id TEXT,
  event TEXT, tool TEXT, json TEXT);
CREATE INDEX IF NOT EXISTS ev_session ON events(session_id, id);"""


class App:
    def __init__(self, db, plan=None):
        p = Path(db).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            os.close(os.open(p, os.O_CREAT, 0o600))
        self.db = sqlite3.connect(p, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.plan = plan
        # ponytail: one global lock for writes/state/snapshot; fine for one local user, shard per session if it ever contends
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.version = 0
        self.state = State()
        self.states = {}  # session_id -> State; self.state = most recently active one
        r = self.db.execute("SELECT session_id FROM events GROUP BY session_id ORDER BY max(ts) DESC LIMIT 1").fetchone()
        if r:
            for (j,) in self.db.execute("SELECT json FROM events WHERE session_id=? ORDER BY id", r):
                try:
                    self.state.apply(json.loads(j))
                except Exception:
                    pass  # skip bad rows

    def add(self, ev):
        ev.setdefault("ts", ev.get("_ts") or time.time())
        with self.cond:
            self.db.execute("INSERT INTO events(ts,session_id,agent_id,event,tool,json) VALUES(?,?,?,?,?,?)",
                            (ev["ts"], ev.get("session_id"), ev.get("agent_id"), ev.get("hook_event_name"),
                             ev.get("tool_name"), json.dumps(ev)))
            self.db.commit()
            self.state = self.states.setdefault(ev.get("session_id"), State())
            self.state.apply(ev)
            self.version += 1
            self.cond.notify_all()

    def snapshot(self):
        with self.lock:
            s = self.state.snapshot()
        path = Path(self.plan) if self.plan else Path(s["session"]["cwd"] or ".") / "ROADMAP/PLAN.md"
        try:
            s["plan"] = {"path": str(path), **parse_plan(path.read_text())}
        except OSError:
            pass
        return s


def make_server(app, port=4999):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body=b"", ctype="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def ok_host(self):
            h = self.headers.get("Host")
            if h in {f"127.0.0.1:{port}", f"localhost:{port}", f"127.0.0.1:{self.server.server_port}",
                     "127.0.0.1:4999", "localhost:4999"}:
                return True
            self.send(403, b"bad host")

        def do_POST(self):
            if not self.ok_host():
                return
            if self.path != "/event":
                return self.send(404)
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self.send(415)
            try:
                ev = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                assert isinstance(ev, dict)
            except Exception:
                return self.send(400)
            app.add(ev)
            self.send(200)

        def do_GET(self):
            if not self.ok_host():
                return
            if self.path == "/snapshot":
                return self.send(200, json.dumps(app.snapshot()).encode(), "application/json")
            if self.path == "/events":
                return self.sse()
            f = Path(__file__).parent / "index.html"
            if self.path == "/" and f.exists():
                return self.send(200, f.read_bytes(), "text/html")
            self.send(404)

        def sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            seen = -1
            try:
                while True:
                    with app.cond:
                        if app.version == seen and not app.cond.wait_for(lambda: app.version != seen, 15):
                            self.wfile.write(b": hb\n\n")
                            self.wfile.flush()
                            continue
                        seen = app.version
                    time.sleep(0.5)  # coalesce bursts
                    self.wfile.write(b"data: " + json.dumps(app.snapshot()).encode() + b"\n\n")
                    self.wfile.flush()
            except OSError:
                pass

    s = ThreadingHTTPServer(("127.0.0.1", port), H)
    s.daemon_threads = True
    return s


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--db", default="~/.cache/claude-dashboard/events.db")
    a.add_argument("--plan")
    a.add_argument("--port", type=int, default=4999)
    a = a.parse_args()
    make_server(App(a.db, a.plan), a.port).serve_forever()
