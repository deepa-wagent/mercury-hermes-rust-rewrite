import base64
import contextlib
import hashlib
import http.server
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from packages import Packages
from terminal import Terminal
from websockets.sync.client import connect

BASE = Path(__file__).resolve().parent


class Replies(http.server.BaseHTTPRequestHandler):
    count = 0

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Replies)
threading.Thread(target=server.serve_forever, daemon=True).start()
client = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def env(root):
    for n in ["home", "tmp", "profile", "home/roaming", "home/local"]:
        (root / n).mkdir(exist_ok=True, parents=True, mode=0o700)
    home = root / "home"
    settings = {
        k: os.environ[k]
        for k in (
            "PATH",
            "WINDIR",
            "SYSTEMROOT",
            "COMSPEC",
            "PATHEXT",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMDATA",
            "SYSTEMDRIVE",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
            "OS",
        )
        if k in os.environ
    }
    return dict(
        **settings,
        USERPROFILE=str(home),
        APPDATA=str(home / "roaming"),
        LOCALAPPDATA=str(home / "local"),
        TEMP=str(root / "tmp"),
        TMP=str(root / "tmp"),
        HOME=str(home),
        CFFIXED_USER_HOME=str(home),
        TMPDIR=str(root / "tmp"),
        XDG_CONFIG_HOME=str(home / "cfg"),
        XDG_DATA_HOME=str(home / "local"),
        XDG_CACHE_HOME=str(home / "cache"),
        LANG="C",
        LC_ALL="C",
        MERCURY_DATA_DIR=str(root / "profile"),
        MERCURY_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
        MERCURY_MODEL="fixture",
        MERCURY_API_KEY="local-test-only",
    )


def executable(package):
    return Path(package).resolve(strict=True)


def call(root, package, *args):
    return subprocess.run(
        [str(executable(package)), *args],
        cwd=root,
        env=env(root),
        stdin=subprocess.DEVNULL,
        timeout=45,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def elapsed(t):
    return round((time.perf_counter() - t) * 1000, 1)


def query(root, port, path, body=None):
    auth = (
        {}
        if path == "/health"
        else {
            "Authorization": "Bearer "
            + (root / "profile/gateway.token").read_text().strip()
        }
    )
    req = urllib.request.Request(
        "http://127.0.0.1:" + str(port) + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **auth},
    )
    with client.open(req, timeout=25) as r:
        assert r.status in [200, 201, 202]
        if path == "/health":
            return True
        return json.load(r)


@contextlib.contextmanager
def gateway(root, package):
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    settings = env(root)
    req = lambda path, body=None: query(root, port, path, body)
    argv = [
        str(executable(package)),
        "gateway",
        "--data-dir",
        str(root / "profile"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    with (root / "gateway.log").open("wb") as log:
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            argv,
            cwd=root,
            env=settings,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        try:
            while time.perf_counter() - t0 < 35:
                if proc.poll() is not None:
                    raise RuntimeError(
                        "Early gateway exit "
                        + str(proc.returncode)
                        + " "
                        + (root / "gateway.log").read_text(errors="replace")[-320:]
                    )
                try:
                    if req("/health"):
                        break
                except (OSError, ValueError):
                    time.sleep(0.004)
            else:
                raise TimeoutError("health")
            yield req, t0, elapsed(t0), port
        finally:
            if proc.poll() is None:
                if os.name == "nt":
                    try:
                        control(
                            root / "profile", "rust.stop", **identity(root / "profile")
                        )
                    except (EOFError, BrokenPipeError, json.JSONDecodeError):
                        # The owner can finish closing its control pipe before responding.
                        # The exit code below remains mandatory.
                        proc.wait(timeout=15)
                    except Exception:
                        if proc.poll() is None:
                            proc.kill()
                        raise
                else:
                    proc.terminate()
            try:
                code = proc.wait(timeout=35)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            assert code == 0, code


def turn(req, text, sid=None):
    prev = Replies.count
    body = {"input": text}
    if sid:
        body["session_id"] = sid
    s = req("/v1/runs", body)
    if sid:
        assert sid == s["session_id"]
    uri = "/v1/runs/" + urllib.parse.quote(s["run_id"], safe="")
    until = time.monotonic() + 45
    while time.monotonic() < until:
        obj = req(uri)
        if obj.get("status") == "completed":
            assert obj["output"] == "OK" and Replies.count == prev + 1
            return s["session_id"]
        if obj.get("status") in ("failed", "cancelled"):
            raise ValueError("Fixture completion failed")
        time.sleep(0.007)
    raise TimeoutError("completion")


def control(profile, verb, **params):
    msg = (
        json.dumps({"protocol": 1, "id": 1, "verb": verb, "params": params}).encode()
        + b"\n"
    )
    if os.name == "nt":
        key = hashlib.sha256(str(profile.resolve()).lower().encode()).hexdigest()[:16]
        with open(r"\\.\pipe\hermes-gateway-" + key, "r+b", buffering=0) as pipe:
            pipe.write(msg)
            data = json.loads(pipe.readline())
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10)
            sock.connect(str(profile / "gateway.sock"))
            sock.sendall(msg)
            data = json.loads(sock.makefile("rb").readline())
    if not data["ok"]:
        raise RuntimeError(verb + " refused: " + str(data.get("error", ""))[:180])
    return data["result"]


def identity(profile):
    info = control(profile, "identify")
    assert Path(info["hermes_home"]).resolve() == profile.resolve()
    return {"profile_id": info["hermes_home"], "instance_id": info["instance_id"]}


def single_owner(root, package):
    profile = root / "profile"
    before = identity(profile)
    result = subprocess.run(
        [
            str(package),
            "gateway",
            "--data-dir",
            str(profile),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
        ],
        cwd=root,
        env=env(root),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert identity(profile) == before
    assert not result.stdout.strip() or result.returncode != 0
    print("PASS duplicate launch left one owner")


class Peer:
    def __init__(self, req, port, root):
        profile = root / "profile"
        ticket = control(
            profile, "session-ticket", **identity(profile), purpose="interactive"
        )["ticket"]
        self.manager = connect(
            f"ws://127.0.0.1:{port}/api/ws?native_dial=1",
            subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + ticket],
            proxy=None,
            open_timeout=12,
            close_timeout=3,
        )
        self.ws = self.manager.__enter__()
        self.pending = []
        self.n = 0
        self.event("gateway.ready")

    def read(self):
        d = json.loads(self.ws.recv(timeout=15))
        if d.get("method") == "event":
            self.pending.append(d["params"])
        return d

    def event(self, kind):
        until = time.monotonic() + 25
        while time.monotonic() < until:
            for i, x in enumerate(self.pending):
                if x["type"] == kind:
                    return self.pending.pop(i)
            self.read()
        raise RuntimeError(kind)

    def call(self, m, **params):
        self.n += 1
        self.ws.send(
            json.dumps({"jsonrpc": "2.0", "id": self.n, "method": m, "params": params})
        )
        while True:
            d = self.read()
            if d.get("id") == self.n:
                if "error" in d:
                    raise ValueError(m, str(d["error"])[:240])
                return d["result"]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return self.manager.__exit__(*a)


class State:
    clocks = 0
    effects = 0
    canceling = threading.Event()
    finish = threading.Event()


def interactive(self):
    messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
        "messages"
    ]
    last = messages[-1]
    text = str(last.get("content", ""))
    if last.get("role") == "tool":
        State.effects += 1
        chunks = [({"content": "Clock observed exactly once."}, "stop")]
    elif "Time check" in text:
        State.clocks += 1
        chunks = [
            ({"content": "Requesting time."}, None),
            (
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "simple_time",
                            "function": {"name": "get_current_time", "arguments": "{}"},
                        }
                    ]
                },
                "tool_calls",
            ),
        ]
    elif "Cancel test" in text:
        State.canceling.set()
        State.finish.wait(8)
        chunks = [({"content": "Delayed response"}, "stop")]
    else:
        chunks = [({"content": "OK"}, "stop")]
    Replies.count += 1
    payload = (
        "".join(
            "data: "
            + json.dumps(
                {"choices": [{"index": 0, "delta": d, "finish_reason": reason}]}
            )
            + "\n\n"
            for d, reason in chunks
        )
        + "data: [DONE]\n\n"
    )
    payload = payload.encode()
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.send_header("Content-Length", str(len(payload)))
    self.end_headers()
    try:
        self.wfile.write(payload)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass


Replies.do_POST = interactive


def digest(folder):
    return {
        str(f.relative_to(folder)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in folder.rglob("*")
        if f.is_file()
    }


def history(req, sid):
    rows = req("/api/sessions/" + sid + "/messages")
    return rows.get("messages", rows) if isinstance(rows, dict) else rows


def attached(root, req, port):
    label = "Release rehearsal " + str(State.effects + 1)
    folder = root / ("workspace" + str(State.effects + 1))
    folder.mkdir()
    with Peer(req, port, root) as peer:
        p = peer.call("projects.create", name=label, folders=[str(folder)], use=True)[
            "project"
        ]["id"]
        sid = peer.call(
            "session.create",
            title="One durable result",
            project_id=p,
            cwd=str(folder),
            model="fixture",
        )["session_id"]
        item = peer.call(
            "file.attach",
            session_id=sid,
            name="evidence.txt",
            data_url="data:text/plain;base64,"
            + base64.b64encode(b"Fixture content.").decode(),
        )
        assert item["attached"]
        submit = {
            "session_id": sid,
            "submission_id": "unique-sample-approval",
            "text": "Time check",
            "attachments": [{"path": item["path"]}],
        }
        receipt = peer.call("prompt.submit", **submit)
        print("project, session, attachment and submission", receipt["status"])
        approval = peer.event("approval.request")
        prompt = approval["payload"]["prompt_id"]
        generation = approval["execution_generation"]
        assert "once" in approval["payload"]["choices"]
    with Peer(req, port, root) as other:
        snapshot = other.call("session.resume", session_id=sid)
        assert any(s.get("prompt_id") == prompt for s in snapshot["prompts"])
        action = other.call(
            "approval.respond",
            session_id=sid,
            prompt_id=prompt,
            execution_generation=generation,
            choice="once",
        )
        assert action["status"] == "resolved"
        answer = other.event("message.complete")
        assert answer["payload"]["text"] == "Clock observed exactly once."
        print("second client confirmed pending tool and received reply")
    return sid, p, receipt["admission_id"], submit, label


def check_saved(root, req, port, details):
    sid, p, aid, _submit, label = details
    with Peer(req, port, root) as other:
        other.call("session.resume", session_id=sid)
        receipt = other.call("prompt.receipt", session_id=sid, admission_id=aid)
        assert receipt["admission_id"] == aid and receipt["status"] == "terminal"
        assert other.call("projects.get", id=p)["project"]["name"] == label
        hist = other.call("session.history", session_id=sid)["messages"]
        assert sum(1 for h in hist if h.get("name") == "get_current_time") == 1
        assert (
            sum(1 for h in hist if h.get("content") == "Clock observed exactly once.")
            == 1
        )
        assert "evidence.txt" in json.dumps(hist)
        assert State.effects == State.clocks
        blobs = [
            f
            for f in (root / "profile").rglob("*")
            if f.is_file()
            and f.stat().st_size == len(b"Fixture content.")
            and f.read_bytes() == b"Fixture content."
        ]
        assert blobs, "attachment bytes missing"
        print("project, attached file reference and single tool result recovered")


def cancel(req):
    rid = req("/v1/runs", {"input": "Cancel test"})["run_id"]
    url = "/v1/runs/" + urllib.parse.quote(rid, safe="")
    assert State.canceling.wait(10)
    try:
        req(url + "/stop", {})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if req(url)["status"] in ("cancelled", "interrupted"):
                print("cancel settled")
                return
            time.sleep(0.025)
        raise TimeoutError("cancellation")
    finally:
        State.finish.set()


def replay(packages, root):
    env(root)
    profile = root / "profile"
    (profile / "agent-settings.json").write_text('{"approval_mode":"manual"}\n')
    stable = packages.activate("stable")
    print("Initial stable version", call(root, stable, "--version").strip())
    with gateway(root, stable) as (req, _, __, port):
        session = turn(req, "Before upgrade")
        proof = attached(root, req, port)
    backup = root / "backup"
    shutil.copytree(profile, backup)
    saved = digest(profile)
    assert digest(backup) == saved
    candidate = packages.activate("candidate")
    terminal = Terminal(packages.work, root, env(root))
    print("Candidate", call(root, candidate, "--version").strip())
    with gateway(root, candidate) as (req, _, __, port):
        single_owner(root, candidate)
        check_saved(root, req, port, proof)
        assert "Before upgrade" in json.dumps(history(req, session))
        assert turn(req, "After upgrade", session) == session
        terminal.test_chat("candidate", session)
        new = attached(root, req, port)
        cancel(req)
    check_imports(root, candidate)
    with gateway(root, candidate) as (req, _, __, port):
        check_saved(root, req, port, proof)
        check_saved(root, req, port, new)
        assert "After upgrade" in json.dumps(history(req, session))
        assert State.effects == State.clocks == 2
        import_history(req)
    print("PASS v0.5.0 to v0.6.0 with restart and one result per approval")
    packages.interrupt()
    with gateway(root, candidate) as (req, _, __, port):
        check_saved(root, req, port, new)
        assert "After upgrade" in json.dumps(history(req, session))
    print("PASS candidate usable after interrupted staging")
    update_failure = None
    try:
        terminal.update()
    except (RuntimeError, AssertionError, OSError, subprocess.SubprocessError) as error:
        update_failure = error
        print(
            "Terminal update failed, continuing independent Desktop recovery checks:",
            error,
        )
    later = packages.activate("later")
    version = call(root, later, "--version").strip()
    print("Rehearsal package", version)
    assert "0.6.1" in version
    with gateway(root, later) as (req, _, __, port):
        single_owner(root, later)
        check_saved(root, req, port, proof)
        check_saved(root, req, port, new)
        import_history(req)
        if update_failure is None:
            terminal.test_chat("later", session)
        assert turn(req, "After second update", session) == session
    with gateway(root, later) as (req, _, __, port):
        assert "After second update" in json.dumps(history(req, session))
        assert State.effects == State.clocks == 2
    print("PASS staged build reopened and continued the same chat after relaunch")
    expected = digest(profile)
    profile.rename(root / "retained")
    shutil.copytree(backup, profile)
    assert digest(profile) == saved
    prior = packages.activate("restore")
    with gateway(root, prior) as (req, _, __, port):
        h = json.dumps(history(req, session))
        assert (
            "Before upgrade" in h
            and "After upgrade" not in h
            and "After second update" not in h
        )
        check_saved(root, req, port, proof)
    assert digest(root / "retained") == expected
    print(
        "PASS byte-for-byte backup restored, stable chat reopened, later changes retained separately"
    )
    if update_failure is not None:
        raise update_failure


def check_imports(root, package):
    db = root / "state.db"

    def run_import():
        before = hashlib.sha256(db.read_bytes()).digest()
        result = json.loads(
            call(
                root,
                package,
                "gateway",
                "import-sessions",
                "--all",
                str(db),
                "--data-dir",
                str(root / "profile"),
                "--json",
            )
        )
        assert result["failed"] == 0
        assert before == hashlib.sha256(db.read_bytes()).digest()

    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.executescript("""CREATE TABLE sessions(id TEXT PRIMARY KEY,source TEXT,started_at REAL,title TEXT);
CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT);
INSERT INTO sessions VALUES('test-history','cli',1,'Release history');
INSERT INTO messages VALUES(1,'test-history','user','First imported'),(2,'test-history','assistant','First answer');""")
    run_import()
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.executescript(
            """INSERT INTO messages VALUES(3,'test-history','user','Next imported'),(4,'test-history','assistant','Next answer');"""
        )
    run_import()
    run_import()


def import_history(req):
    response = req("/api/sessions")
    sessions = (
        response.get("sessions", response) if isinstance(response, dict) else response
    )
    matches = [s for s in sessions if s["title"] == "Release history"]
    assert len(matches) == 1
    h = history(req, matches[0].get("id") or matches[0]["session_id"])
    assert [m["content"] for m in h if m["role"] == "user"] == [
        "First imported",
        "Next imported",
    ]
    print("duplicate-free incremental import confirmed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(
        dir=os.getenv("RUNNER_TEMP") if os.name == "nt" else "/tmp"
    ) as scratch:
        root = Path(scratch).resolve()
        replay(Packages(root, Path(sys.argv[1]).resolve()), root)
