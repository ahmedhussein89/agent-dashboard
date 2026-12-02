# throwaway spike logger
import json,os,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
P=os.path.expanduser("~/.cache/claude-dashboard/spike.jsonl");os.makedirs(os.path.dirname(P),exist_ok=True)
class H(BaseHTTPRequestHandler):
    def do_POST(s):
        b=json.loads(s.rfile.read(int(s.headers.get("Content-Length",0))) or b"{}")
        with open(os.open(P,os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o600),"a") as f: f.write(json.dumps({"_ts":time.time(),**b})+"\n")
        s.send_response(200);s.send_header("Content-Length","0");s.end_headers()
    def log_message(*a):pass
ThreadingHTTPServer(("127.0.0.1",4999),H).serve_forever()
