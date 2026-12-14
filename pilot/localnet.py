"""Process supervision and loopback-only HTTP. No redirects, proxy or fallback."""

import base64
import hashlib
import json
import os
import queue
import signal
import socket
import subprocess as sp
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException

from archive import require


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def event(out, kind, **fields):
    with (out / "events.jsonl").open("a", encoding="utf-8") as f:
        print(json.dumps(dict(utc=utc(), kind=kind, **fields)), file=f)


def http(port, path, data=None, raw=False):
    require(type(port) is int and 0 < port < 65536, "bad local port")
    conn = HTTPConnection("127.0.0.1", port, timeout=0.25 if path == "/health" else 4)
    method = "GET" if data is None else "PUT"
    headers = {
        "Accept": "application/vnd.ipld.raw" if raw else "application/json",
        "Cache-Control": "no-cache, no-store",
        "Connection": "close",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    try:
        conn.request(method, path, data, headers)
        r = conn.getresponse()
        b = r.read()
        return {
            "utc": utc(),
            "method": method,
            "port": port,
            "path": path,
            "status": r.status,
            "content_type": r.getheader("Content-Type"),
            "cache_control": r.getheader("Cache-Control"),
            "body": base64.b64encode(b).decode() if raw else b.decode(),
        }
    finally:
        conn.close()


def service_env(home):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "SYSTEMDRIVE", "PATHEXT", "LANG"}
    }
    env.update(
        STORETHEINDEX_PATH=str(home),
        TEMP=str(home),
        TMP=str(home),
        TMPDIR=str(home),
        NO_PROXY="*",
        AWS_EC2_METADATA_DISABLED="true",
        GOMAXPROCS="4",
        GOLOG_LOG_FMT="nocolor",
    )
    return env


def unique_ports():
    with ExitStack() as stack:
        socks = [stack.enter_context(socket.socket()) for _ in range(3)]
        for sock in socks:
            sock.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]


@contextmanager
def publisher(exe, home, out, label):
    """Start one publisher and wait up to ten seconds for each command response."""
    folder = home / label
    folder.mkdir()
    for name in ("data.car", "control.raw"):
        (folder / name).write_bytes((out / name).read_bytes())
    with (out / f"{label}.log").open("wb") as log:
        proc = sp.Popen(
            [exe],
            cwd=folder,
            env=service_env(folder),
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=log,
            text=True,
            encoding="utf-8",
        )
        lines = queue.Queue()

        def collect():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        def rpc(**cmd):
            if cmd:
                print(json.dumps(cmd), file=proc.stdin, flush=True)
            try:
                line = lines.get(timeout=10)
            except queue.Empty:
                raise TimeoutError(f"{label} publisher command timed out")
            require(line is not None, f"{label} publisher exited, see {label}.log")
            result = json.loads(line)
            event(out, "publisher", label=label, command=cmd or {"op": "start"}, response=result)
            return result

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            info = rpc()
            require(
                info["pid"] == proc.pid
                and info["address"] == f"/ip4/127.0.0.1/tcp/{info['port']}/http",
                f"unexpected {label} bind",
            )
            yield info, rpc
        finally:
            proc.stdin.close()
            try:
                proc.wait(8)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            reader.join(2)
            proc.stdout.close()
            event(out, "publisher_exit", label=label, code=proc.returncode)
            require(proc.returncode == 0, f"{label} publisher failed, see {label}.log")


class Index:
    def __init__(self, exe, home, out, peers):
        self.exe, self.out = exe, out
        self.db = home / "index"
        self.db.mkdir()
        self.env = service_env(self.db)
        self.find, self.ingest, p2p = unique_ports()
        init = [
            "init",
            "--no-bootstrap",
            "--store",
            "pebble",
            "--pubsub-topic",
            "/handover/local/" + home.name,
        ]
        result = sp.run(
            [exe, *init],
            check=False,
            cwd=self.db,
            env=self.env,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            timeout=20,
        )
        (out / "init.log").write_bytes(result.stdout)
        event(out, "init", command=["storetheindex", *init], code=result.returncode)
        result.check_returncode()
        config = self.db / "config"
        cfg = load(config)
        cfg["Bootstrap"] = {"Peers": [], "MinimumPeers": 0}
        cfg["Peering"] = {"Peers": []}
        cfg["Finder"]["Webpage"] = f"http://127.0.0.1:{self.find}/health"
        cfg["Ingest"]["AdvertisementMirror"] = {"MainMode": "none", "External": []}
        cfg["Addresses"].update(
            Admin="none",
            Finder=f"/ip4/127.0.0.1/tcp/{self.find}",
            Ingest=f"/ip4/127.0.0.1/tcp/{self.ingest}",
            P2PAddr=f"/ip4/127.0.0.1/tcp/{p2p}",
            CarMirror="none",
            ReverseIndexer="none",
        )
        cfg["Ingest"].update(
            ResendDirectAnnounce=False,
            IngestWorkerCount=2,
            HttpSyncTimeout="30s",
            SyncTimeout="45s",
            Skip500EntriesError=False,
        )
        cfg["Discovery"].update(
            FilterIPs=False,
            PollInterval="24h",
            Policy={"Allow": False, "Except": [p["id"] for p in peers.values()], "Publish": False},
        )
        cfg["Indexer"].update(CacheSize=0, PebbleDisableWAL=False, PebbleBlockCacheSize="32Mi")
        save(config, cfg)
        del cfg["Identity"]["PrivKey"]
        save(out / "index-config.public.json", cfg)
        self.cfg = cfg
        self.generation = 0

    def inventory(self):
        dirs = [
            self.db / self.cfg["Datastore"]["Dir"],
            self.db / self.cfg["Indexer"]["ValueStoreDir"],
        ]
        return {
            p.relative_to(self.db).as_posix(): sha(p)
            for d in dirs
            for p in d.rglob("*")
            if p.is_file()
        }

    @contextmanager
    def running(self):
        self.generation += 1
        args = ["daemon", "--watch-config=false"]
        with (self.out / f"index-{self.generation}.log").open("wb") as log:
            proc = sp.Popen(
                [self.exe, *args],
                cwd=self.db,
                env=self.env,
                stdout=log,
                stderr=log,
                creationflags=sp.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            try:
                event(
                    self.out,
                    "index_start",
                    generation=self.generation,
                    pid=proc.pid,
                    database=self.db.parent.name + "/index",
                    command=["storetheindex", *args],
                )
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    require(proc.poll() is None, "indexer exited during startup, see index log")
                    try:
                        reply = http(self.find, "/health")
                        if reply["status"] == 200 and "v0.14.1" in reply["body"]:
                            event(self.out, "health", response=reply)
                            break
                    except (OSError, HTTPException):
                        pass
                    time.sleep(0.1)
                else:
                    raise TimeoutError("indexer startup")
                yield
                require(proc.poll() is None, "indexer exited unexpectedly")
            finally:
                if proc.poll() is None:
                    try:
                        proc.send_signal(
                            signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT
                        )
                        proc.wait(25)
                    except (OSError, sp.TimeoutExpired):
                        proc.kill()
                        proc.wait()
                        raise
                event(
                    self.out,
                    "index_exit",
                    generation=self.generation,
                    pid=proc.pid,
                    code=proc.returncode,
                )
                require(proc.returncode == 0, "indexer did not exit cleanly")
