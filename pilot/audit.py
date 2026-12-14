"""Recalculate each decision from the saved responses and check the event order."""

import json
import subprocess as sp
from datetime import datetime

from archive import cid, derive, entry, require
from checker import CONTEXT, head
from experiment import CHECKS, PAUSE, assess, score
from localnet import load, sha

PLAN = [
    ("source", "A"),
    ("control", "A"),
    ("partial", "B"),
    ("repair", "B"),
    ("remove", "A"),
    ("return", "A"),
    ("remove_again", "A"),
]


def verify_ads(out, publisher, peers, ctl, expected, injection):
    ads = load(out / "advertisements.json")
    require(list(ads) == [a for a, _ in PLAN], "incomplete advertisement history")
    if publisher is not None:
        raw = sp.check_output(
            [publisher, "verify", out / "ads", *(a["cid"] for a in ads.values())], timeout=15
        )
        require(
            [json.loads(line) for line in raw.splitlines()] == list(ads.values()),
            "saved ad data differs from signed content",
        )
    all_hashes = [b["multihash"] for b in expected["blocks"]]
    omit = injection["omitted"]
    require(
        len(set(omit)) == len(omit) == 2
        and set(omit) < set(all_hashes[1:])
        and injection["corrupt"] in all_hashes[1:],
        "invalid injection set",
    )
    wanted = dict(
        source=all_hashes,
        control=[ctl["multihash"]],
        partial=[h for h in all_hashes if h not in omit],
        repair=omit,
        remove=[],
        **{"return": all_hashes},
        remove_again=[],
    )
    prev = {}
    for name, label in PLAN:
        ad, peer = ads[name], peers[label]
        require(
            ad["signer"] == peer["id"]
            and ad["address"] == [peer["address"]]
            and ad["previous"] == prev.get(label, "")
            and ad["metadata"] == peer["metadata"]
            and ad["context"] == CONTEXT["control" if name == "control" else label]
            and ad["hashes"] == wanted[name]
            and ad["remove"] == (not wanted[name]),
            f"unexpected ad {name}",
        )
        prev[label] = ad["cid"]
        require(
            "/ipni/v1/ad/" + ad["cid"] in (out / (label + ".log")).read_text(),
            f"missing indexer fetch for {name}",
        )
    return ads


def timeline(out, info, ads, results):
    events = [json.loads(line) for line in (out / "events.jsonl").read_bytes().splitlines()]

    def rows(kind):
        return [r for r in events if r["kind"] == kind]

    def pos(kind, name):
        hits = [i for i, r in enumerate(events) if r["kind"] == kind and r.get("name") == name]
        require(len(hits) == 1, f"missing or repeated {kind} {name}")
        return hits[0]

    require(
        [d["name"] for d in rows("decision")] == list(CHECKS)
        and all(d["decision"] == results[d["name"]]["decision"] for d in rows("decision")),
        "decision history",
    )
    require(
        [d["name"] for d in rows("announce")] == list(ads)
        and [d["name"] for d in rows("confirmed")] == list(ads),
        "incomplete announcement history",
    )
    for name, label in PLAN:
        signed, sent, ack = pos("signed", name), pos("announce", name), pos("confirmed", name)
        ad = ads[name]["cid"]
        req, res = events[sent]["request"], events[sent]["response"]
        require(
            signed < sent < ack
            and events[signed]["cid"] == ad == events[ack]["cid"]
            and req["Cid"]["/"] == ad
            and res["port"] == info["ingest"]
            and res["path"] == "/announce"
            and res["method"] == "PUT"
            and res["status"] in (200, 204),
            "invalid HTTP announcement receipt",
        )
        poll = events[ack - 1]
        require(
            poll["kind"] == "poll"
            and poll["name"] == name
            and head(poll["response"], info["publishers"][label], info["finder"]) == ad,
            "missing provider receipt",
        )
    require(
        pos("decision", "04-ready")
        < pos("signed", "remove")
        < pos("notice_withheld", "remove")
        < pos("decision", "05-withheld")
        < pos("announce", "remove")
        < pos("confirmed", "remove")
        < pos("decision", "06-withdrawn"),
        "withdrawal order",
    )
    waiting = [
        i
        for i, r in enumerate(events)
        if r["kind"] == "publisher" and r["label"] == "B" and r["response"].get("waiting")
    ]
    release = [
        i
        for i, r in enumerate(events)
        if r["kind"] == "publisher" and r["label"] == "B" and r["response"].get("released")
    ]
    require(
        len(waiting) == len(release) == 1
        and pos("announce", "repair")
        < waiting[0]
        < pos("decision", "02-delayed")
        < release[0]
        < pos("confirmed", "repair")
        < pos("decision", "03-bad-bytes"),
        "ad was not held in flight",
    )
    first, second = rows("index_start")
    db = load(out / "restart.json")
    require(
        first["database"] == second["database"] == db["directory"] == info["temp_id"] + "/index"
        and first["pid"] != second["pid"]
        and db["closed"] == db["before_reopen"]
        and all(
            any(k.startswith(d + "/") for k in db["closed"]) for d in ("datastore", "valuestore")
        )
        and [r["code"] for r in rows("index_exit")] == [0, 0]
        and [r["code"] for r in rows("publisher_exit")] == [0, 0],
        "incomplete persisted restart",
    )
    require(
        pos("decision", "07-withdrawn")
        < events.index(rows("index_exit")[0])
        < events.index(second)
        < pos("decision", "08-restart")
        < pos("signed", "return")
        < pos("confirmed", "return")
        < pos("decision", "09-reannounced")
        < pos("signed", "remove_again")
        < pos("confirmed", "remove_again")
        < pos("decision", "10-final"),
        "restart or reannouncement order",
    )
    for name in list(CHECKS)[4:8] + list(CHECKS)[9:]:
        wait = pos("wait", name)
        require(wait < pos("decision", name) and events[wait]["elapsed_s"] >= PAUSE, "cache wait")


def audit(out, publisher):
    run = load(out / "run.json")
    require(
        run["outcome"] == "COMPLETED"
        and run["operational_failure"] is None
        and run["snapshots"] == len(CHECKS),
        "incomplete run",
    )
    setup = load(out / "setup.json")
    peers = setup["publishers"]
    manifest = derive((out / "data.car").read_bytes())
    require(
        manifest == load(out / "manifest.json")
        and setup["copy_sha256"] == {k: manifest["car_sha256"] for k in "AB"}
        and not setup["fallback_to_A"]
        and peers["A"]["pid"] != peers["B"]["pid"]
        and setup["control"] == entry(cid((out / "control.raw").read_bytes())),
        "copy mismatch",
    )
    cfg = load(out / "index-config.public.json")
    policy = cfg["Discovery"]["Policy"]
    require(
        cfg["Indexer"]["CacheSize"] == setup["route_ttl_seconds"] == setup["result_cache_size"] == 0
        and cfg["Bootstrap"] == {"MinimumPeers": 0, "Peers": []}
        and not cfg["Peering"]["Peers"]
        and not cfg["Ingest"]["ResendDirectAnnounce"]
        and not policy["Allow"]
        and not policy["Publish"]
        and set(policy["Except"]) == {p["id"] for p in peers.values()}
        and cfg["Ingest"]["PubSubTopic"] == "/handover/local/" + setup["temp_id"]
        and all(
            a == "none" or a.startswith("/ip4/127.0.0.1/tcp/")
            for a in cfg["Addresses"].values()
            if isinstance(a, str)
        )
        and "PrivKey" not in cfg["Identity"],
        "unsafe configuration",
    )
    errors = []
    for i in (1, 2):
        log = (out / f"index-{i}.log").read_text(encoding="utf-8")
        require(
            "Result cache disabled" in log and "Indexer stopped" in log,
            f"missing startup or shutdown in {out.name}/index-{i}.log",
        )
        errors.extend(
            f"{out.name}/index-{i}.log {line}" for line in log.splitlines() if "\tERROR\t" in line
        )
    injection = load(out / "injections.json")
    ads = verify_ads(out, publisher, peers, setup["control"], manifest, injection)
    results = load(out / "results.json")
    require(list(results) == list(CHECKS), "missing checkpoints")
    last_end = run["started"]
    for n, name in enumerate(CHECKS):
        snap = load(out / "responses" / (name + ".json"))
        require(
            snap["generation"] == (1 if n < 7 else 2)
            and last_end <= snap["start"] <= snap["finish"] <= run["finished"],
            "snapshot chronology",
        )
        if name in ("07-withdrawn", "11-final"):
            elapsed = datetime.fromisoformat(
                snap["start"].replace("Z", "+00:00")
            ) - datetime.fromisoformat(last_end.replace("Z", "+00:00"))
            require(elapsed.total_seconds() >= PAUSE - 0.01, "checks too close together")
        last_end = snap["finish"]
        actual = assess(out, name, snap, ads)
        require(actual == results[name], f"cannot reproduce {name} from captured replies")
        score(name, actual, manifest, injection)
    timeline(out, setup, ads, results)
    require("/ipfs/" not in (out / "A.log").read_text(), "unexpected A retrieval")
    log = (out / "B.log").read_text()
    for block in manifest["blocks"]:
        require(
            log.count("GET /ipfs/" + block["cid"] + "?format=raw") == len(CHECKS),
            "missing or repeated B retrieval",
        )
    return setup, errors


def both(folder, publisher):
    (a, first), (b, second) = [audit(folder / ("run-" + i), publisher) for i in "12"]
    require(
        a["temp_id"] != b["temp_id"]
        and len({peer["id"] for s in (a, b) for peer in s["publishers"].values()}) == 4
        and a["copy_sha256"] == b["copy_sha256"],
        "runs must be independent, archives identical",
    )
    return first + second


def verify_clean_runs(folder, publisher):
    errors = both(folder, publisher)
    require(not errors, "Indexer errors recorded in " + "\n".join(errors))


def inventory(folder):
    return "".join(
        f"{sha(p)}  {p.relative_to(folder).as_posix()}\n"
        for p in sorted(folder.rglob("*"), key=lambda f: f.relative_to(folder).as_posix())
        if p.is_file() and p != folder / "SHA256SUMS"
    )


def verify_checksums(folder):
    # The archived Windows manifest was sorted case-insensitively. Keep every
    # digest and path byte-sensitive, including duplicates, in either order.
    expected = (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    actual = inventory(folder).splitlines()
    require(sorted(expected) == sorted(actual), "checksum or file-set mismatch")
