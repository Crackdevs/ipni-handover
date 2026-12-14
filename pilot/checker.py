"""Compare the CAR manifest with the lookup results and the bytes served by B."""

import json
from base64 import b64decode
from hashlib import sha256

from archive import derive, require

CONTEXT = {"A": "source-copy", "B": "replacement-copy", "control": "other-listing"}


def unpack(reply, path, port):
    require(
        reply["path"] == path and reply["port"] == port and reply["status"] == 200,
        f"wrong endpoint or unsuccessful response for {path}",
    )
    require(reply["method"] == "GET" and reply["utc"], "missing request evidence")
    return reply["body"]


def head(reply, pub, finder):
    info = json.loads(unpack(reply, "/providers/" + pub["id"], finder))
    target = {"ID": pub["id"], "Addrs": [pub["address"]]}
    require(
        info["AddrInfo"] == target
        and info["Publisher"] == target
        and not info.get("LastError")
        and not info.get("Inactive")
        and not info.get("Lag"),
        "provider unavailable or syncing",
    )
    return info["LastAdvertisement"]["/"]


def matches(reply, block, peers, finder, allowed):
    data = json.loads(unpack(reply, "/cid/" + block["cid"], finder))
    (row,) = data["MultihashResults"]
    require(
        b64decode(row["Multihash"], validate=True).hex() == block["multihash"],
        "lookup returned a different hash",
    )
    found = []
    for result in row["ProviderResults"]:
        provider = result["Provider"]
        ctx = b64decode(result["ContextID"], validate=True)
        labels = [
            label
            for label in allowed
            if CONTEXT[label].encode("utf-8") == ctx
            and peers["A" if label == "control" else label]["id"] == provider["ID"]
        ]
        require(
            len(labels) == 1 and labels[0] not in found, "unexpected or duplicate provider/context"
        )
        label = labels[0]
        peer = peers["A" if label == "control" else label]
        require(
            provider["Addrs"] == [peer["address"]] and result["Metadata"] == peer["metadata"],
            "different retrieval address or metadata",
        )
        found.append(label)
    require(found, "empty finder response")
    return sorted(found)


def evaluate(car, manifest, peers, finder, control, snapshot, expected_heads, retired):
    """Return HOLD if a required observation is missing or inconsistent."""
    try:
        require(manifest == derive(car), "missing or inconsistent manifest")
        require(set(snapshot["registry"]) == {"A", "B"}, "incomplete registry evidence")
        require(
            peers["A"]["id"] != peers["B"]["id"] and peers["A"]["port"] != peers["B"]["port"],
            "indistinguishable providers",
        )
        for label in ("A", "B"):
            peer = peers[label]
            require(
                peer["address"] == f"/ip4/127.0.0.1/tcp/{peer['port']}/http", "non-loopback peer"
            )
        heads = {k: head(snapshot["registry"][k], peers[k], finder) for k in ("A", "B")}
        require(heads == expected_heads and all(heads.values()), "unconfirmed ingestion")
        ids = [b["cid"] for b in manifest["blocks"]]
        require(
            control["cid"] not in ids
            and set(snapshot["find"]) == set(ids)
            and set(snapshot["direct_B"]) == set(ids),
            "incomplete evidence",
        )
        require(
            matches(snapshot["control"], control, peers, finder, ["control"]) == ["control"],
            "lost unrelated listing",
        )
        rows, missing, bad = [], [], []
        for block in manifest["blocks"]:
            key = block["cid"]
            routes = matches(snapshot["find"][key], block, peers, finder, ["A", "B"])
            direct = snapshot["direct_B"][key]
            raw = b64decode(
                unpack(direct, "/ipfs/" + key + "?format=raw", peers["B"]["port"]), validate=True
            )
            require(
                direct["content_type"] == "application/vnd.ipld.raw"
                and direct["cache_control"] == "no-store",
                "unexpected byte type or cache policy",
            )
            actual = "1220" + sha256(raw).hexdigest()
            ok = actual == block["multihash"]
            if "B" not in routes:
                missing.append(block["multihash"])
            if not ok:
                bad.append(block["multihash"])
            rows.append({**block, "routes": routes, "B_multihash": actual, "bytes_ok": ok})
        a = sum("A" in row["routes"] for row in rows)
        root = next(row for row in rows if row["cid"] == manifest["root"])
        issues = []
        if missing:
            issues.append("missing B routes")
        if bad:
            issues.append("incorrect B bytes")
        if a != (0 if retired else len(ids)):
            issues.append("A still present" if retired else "incomplete source")
        return {
            "decision": "HOLD" if issues else ("WITHDRAWAL_CONFIRMED" if retired else "READY"),
            "issues": issues,
            "root_B": "B" in root["routes"],
            "any": sum(bool(r["routes"]) for r in rows),
            "A": a,
            "B": len(ids) - len(missing),
            "verified_B": len(ids) - len(bad),
            "missing_B": missing,
            "wrong_bytes": bad,
            "control_A": True,
            "heads": heads,
            "blocks": rows,
        }
    except (KeyError, TypeError, IndexError, ValueError, AttributeError, OSError) as e:
        return {"decision": "HOLD", "evidence_error": str(e)}
