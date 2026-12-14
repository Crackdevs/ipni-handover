"""Publish, repair and withdraw a local listing, then repeat after an indexer restart."""

import json
import shutil
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from archive import cid, derive, entry, generate, require
from checker import CONTEXT, evaluate, head
from localnet import Index, event, http, load, publisher, save, sha, utc

CHECKS = {
    "01-partial": ("partial", "control", "partial"),
    "02-delayed": ("partial", "control", "partial"),
    "03-bad-bytes": ("bad", "control", "repair"),
    "04-ready": ("ready", "control", "repair"),
    "05-withheld": ("still_A", "control", "repair"),
    "06-withdrawn": ("removed", "remove", "repair"),
    "07-withdrawn": ("removed", "remove", "repair"),
    "08-restart": ("removed", "remove", "repair"),
    "09-reannounced": ("still_A", "return", "repair"),
    "10-final": ("removed", "remove_again", "repair"),
    "11-final": ("removed", "remove_again", "repair"),
}
PAUSE = 1.0


def score(name, result, expected, injection):
    """Compare the observed gaps with the faults introduced by the test."""
    require("evidence_error" not in result, str(result))
    kind = CHECKS[name][0]
    total = expected["unique"]
    missing = injection["omitted"] if kind == "partial" else []
    bad = [injection["corrupt"]] if kind == "bad" else []
    want = {
        "partial": "HOLD",
        "bad": "HOLD",
        "ready": "READY",
        "still_A": "HOLD",
        "removed": "WITHDRAWAL_CONFIRMED",
    }[kind]
    require(
        result["decision"] == want
        and result["root_B"]
        and result["control_A"]
        and result["any"] == total
        and result["A"] == (0 if kind == "removed" else total)
        and result["B"] == total - len(missing)
        and result["verified_B"] == total - len(bad)
        and result["missing_B"] == missing
        and result["wrong_bytes"] == bad,
        f"unexpected result in {name}",
    )


def assess(out, name, snapshot, ads):
    kind, a, b = CHECKS[name]
    info = load(out / "setup.json")
    expected = load(out / "manifest.json")
    result = evaluate(
        (out / "data.car").read_bytes(),
        expected,
        info["publishers"],
        info["finder"],
        info["control"],
        snapshot,
        {"A": ads[a]["cid"], "B": ads[b]["cid"]},
        kind in ("still_A", "removed"),
    )
    return result


class Scenario:
    def __init__(self, home, out, idx, peers, rpc):
        self.home, self.out, self.idx, self.peers, self.rpc = home, out, idx, peers, rpc
        self.ads, self.replies, self.results = {}, {}, {}
        self.control = entry(cid((out / "control.raw").read_bytes()))
        self.manifest = load(out / "manifest.json")
        self.blocks = self.manifest["blocks"]
        self.ids = [b["cid"] for b in self.blocks]
        self.all_ids = {b["multihash"]: b["cid"] for b in self.blocks}
        self.heads = {}
        save(
            out / "setup.json",
            {
                "publishers": peers,
                "finder": idx.find,
                "ingest": idx.ingest,
                "control": self.control,
                "fallback_to_A": False,
                "result_cache_size": 0,
                "route_ttl_seconds": 0,
                "wait_between_checks_seconds": PAUSE,
                "temp_id": home.name,
                "stores": ["A/blocks", "B/blocks"],
                "copy_sha256": {k: sha(home / k / "data.car") for k in peers},
            },
        )
        (out / "ads").mkdir()
        (out / "responses").mkdir()

    def sign(self, label, name, ids, *, remove=False, delay=False):
        result = self.rpc[label](
            op="ad",
            context=CONTEXT["control" if name == "control" else label],
            cids=ids,
            remove=remove,
            delay=delay,
        )
        ad = result["ad"]
        require(
            ad["signer"] == self.peers[label]["id"]
            and ad["previous"] == self.heads.get(label, "")
            and ad["remove"] == remove,
            "ad chain mismatch",
        )
        for c in (ad["cid"], ad["entry"]):
            if c:
                shutil.copyfile(self.home / label / "chain" / c, self.out / "ads" / c)
        self.ads[name], self.replies[name] = ad, result["announce"]
        save(self.out / "advertisements.json", self.ads)
        event(self.out, "signed", label=label, name=name, cid=ad["cid"])

    def announce(self, name):
        msg = self.replies[name]
        reply = http(self.idx.ingest, "/announce", msg)
        event(self.out, "announce", name=name, request=msg, response=reply)
        require(reply["status"] in (200, 204), "announcement rejected")

    def provider(self, label):
        return http(self.idx.find, "/providers/" + self.peers[label]["id"])

    def confirm(self, label, name):
        deadline = time.monotonic() + 20
        target = self.ads[name]["cid"]
        while time.monotonic() < deadline:
            reply = self.provider(label)
            event(self.out, "poll", label=label, name=name, response=reply)
            if reply["status"] == 200:
                info = json.loads(reply["body"])
                require(not info.get("LastError"), str(info.get("LastError")))
                if not info.get("Lag") and (info.get("LastAdvertisement") or {}).get("/") == target:
                    require(
                        head(reply, self.peers[label], self.idx.find) == target, "unconfirmed head"
                    )
                    self.heads[label] = target
                    event(self.out, "confirmed", name=name, cid=target)
                    return
            else:
                require(reply["status"] == 404, "unexpected registration response")
            time.sleep(0.06)
        raise TimeoutError("no ingestion receipt for " + name)

    def publish(self, label, name, ids, **opts):
        self.sign(label, name, ids, **opts)
        self.announce(name)
        self.confirm(label, name)

    def inspect(self, name, wait=False):
        if wait:
            start = time.monotonic()
            time.sleep(PAUSE)
            event(self.out, "wait", name=name, elapsed_s=time.monotonic() - start)
        snap = {
            "start": utc(),
            "generation": self.idx.generation,
            "registry": {k: self.provider(k) for k in self.peers},
            "find": {},
            "direct_B": {},
        }
        path = self.out / "responses" / (name + ".json")
        try:
            snap["control"] = http(self.idx.find, "/cid/" + self.control["cid"])
            for key in self.ids:
                snap["find"][key] = http(self.idx.find, "/cid/" + key)
                # Always test B, including blocks for which B is deliberately unlisted.
                snap["direct_B"][key] = http(
                    self.peers["B"]["port"], "/ipfs/" + key + "?format=raw", raw=True
                )
        finally:
            snap["finish"] = utc()
            save(path, snap)
        result = assess(self.out, name, load(path), self.ads)
        self.results[name] = result
        save(self.out / "results.json", self.results)
        event(self.out, "decision", name=name, decision=result["decision"])
        print(
            f"  {name:18} "
            + json.dumps({k: v for k, v in result.items() if k not in ("blocks", "heads")}),
            flush=True,
        )
        score(name, result, self.manifest, load(self.out / "injections.json"))
        return result

    def first(self):
        self.publish("A", "source", self.ids)
        self.publish("A", "control", [self.control["cid"]])
        # Keep the two omitted hashes outside the checker.
        cuts = (2, 6)
        save(
            self.out / "injections.json",
            {
                "omitted": [self.blocks[i]["multihash"] for i in cuts],
                "corrupt": self.blocks[4]["multihash"],
            },
        )
        self.publish("B", "partial", [c for i, c in enumerate(self.ids) if i not in cuts])
        partial = self.inspect("01-partial")
        # Build the repair from the missing hashes the checker reported.
        self.sign("B", "repair", [self.all_ids[h] for h in partial["missing_B"]], delay=True)
        self.announce("repair")
        deadline = time.monotonic() + 8
        while not self.rpc["B"](op="pending")["waiting"]:
            if time.monotonic() >= deadline:
                raise TimeoutError("no indexer fetch at delay gate")
            time.sleep(0.04)
        self.inspect("02-delayed")
        self.rpc["B"](op="release")
        self.confirm("B", "repair")
        self.rpc["B"](op="corrupt", cid=self.ids[4])
        self.inspect("03-bad-bytes")
        self.rpc["B"](op="corrupt", cid="")
        ready = self.inspect("04-ready")
        require(ready["decision"] == "READY", "replacement is incomplete")
        self.sign("A", "remove", [], remove=True)
        event(self.out, "notice_withheld", name="remove")
        self.inspect("05-withheld", wait=True)
        self.announce("remove")
        self.confirm("A", "remove")
        self.inspect("06-withdrawn", wait=True)
        self.inspect("07-withdrawn", wait=True)

    def second(self):
        self.inspect("08-restart", wait=True)
        self.publish("A", "return", self.ids)
        self.inspect("09-reannounced")
        self.publish("A", "remove_again", [], remove=True)
        self.inspect("10-final", wait=True)
        self.inspect("11-final", wait=True)


def run(out, publisher_exe, index_exe):
    out.mkdir()
    started, clock = utc(), time.monotonic()
    report = {"started": started, "outcome": "HOLD", "operational_failure": None}
    save(out / "run.json", report)
    try:
        (out / "data.car").write_bytes(generate())
        (out / "control.raw").write_bytes(b"Independent A listing outside the migration.\n")
        save(out / "manifest.json", derive((out / "data.car").read_bytes()))
        with tempfile.TemporaryDirectory(prefix="ipni-pilot-") as tmp, ExitStack() as stack:
            home = Path(tmp)
            peers, rpc = {}, {}
            for label in "AB":
                peers[label], rpc[label] = stack.enter_context(
                    publisher(publisher_exe, home, out, label)
                )
            idx = Index(index_exe, home, out, peers)
            scenario = Scenario(home, out, idx, peers, rpc)
            with idx.running():
                scenario.first()
            files = idx.inventory()
            require(
                all(any(k.startswith(d + "/") for k in files) for d in ("datastore", "valuestore")),
                "missing persisted database",
            )
            save(
                out / "restart.json",
                {
                    "directory": home.name + "/index",
                    "closed": files,
                    "before_reopen": idx.inventory(),
                },
            )
            require(
                files == load(out / "restart.json")["before_reopen"],
                "database changed before restart",
            )
            with idx.running():
                scenario.second()
        report.update(outcome="COMPLETED", snapshots=len(scenario.results))
    except Exception as e:
        report["operational_failure"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        # Preserve the complete process output without machine-specific parent paths.
        if "home" in locals():
            parent = str(home.parent)
            for log in out.glob("*.log"):
                raw = log.read_bytes()
                for prefix in (parent.replace("\\", "\\\\"), parent):
                    raw = raw.replace(prefix.encode(), b"<TEMP>")
                log.write_bytes(raw)
        report.update(finished=utc(), duration_seconds=round(time.monotonic() - clock, 3))
        save(out / "run.json", report)
