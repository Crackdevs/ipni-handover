"""Replay the same publisher history across three go-indexer-core releases."""

import json
import os
import subprocess
import sys
import tempfile
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD, MID, NEW = "v0.9.7", "v0.10.0", "v0.11.0"
STEPS = ("publish", "withdraw", "republish", "read")


def wanted(step):
    routes = {
        "old": ["B/red/survivor"],
        "other": ["A/blue/unrelated"],
        "second": ["B/red/survivor"],
        "common": [],
        "new": [],
    }
    if step == "publish":
        routes["old"].insert(0, "A/red/first")
        routes["common"] = ["A/red/first"]
    elif step in ("republish", "read"):
        routes["common"] = ["A/red/next"]
        routes["new"] = ["A/red/next"]
    return routes


def trial(folder, versions, binaries):
    folder.mkdir()
    (folder / "trial.marker").write_text("temporary IPNI trial")
    observations = []
    for v, step in zip(versions, STEPS, strict=True):
        proc = subprocess.run(
            [str(binaries[v]), str(folder), step], check=False, capture_output=True, text=True
        )
        if proc.returncode:
            sys.exit(f"{v} {step} failed. {proc.stderr}")
        obs = json.loads(proc.stdout)
        if obs["version"] != v or obs["step"] != step:
            sys.exit("build metadata mismatch")
        obs["differences"] = {
            k: {"wanted": r, "got": obs["routes"].get(k)}
            for k, r in wanted(step).items()
            if obs["routes"].get(k) != r
        }
        observations.append(obs)
    return observations


def run(work):
    binaries = {}
    for v in [OLD, MID, NEW]:
        binary = work / ("stage-" + v + (".exe" if os.name == "nt" else ""))
        subprocess.run(
            ["go", "build", "-mod=readonly", "-o", str(binary), "../stage.go"],
            cwd=HERE / v,
            check=True,
        )
        binaries[v] = binary
    records = []
    for ix, vs in enumerate(product([OLD, MID, NEW], repeat=3)):
        sequence = vs + (NEW,)
        obs = trial(work / str(ix), sequence, binaries)
        row = {
            "versions": list(sequence),
            "observations": obs,
            "all_checks_pass": all(not o["differences"] for o in obs),
        }
        if obs[-1]["differences"]:
            # Replay in a fresh database to distinguish a persisted mismatch from a bad sequence.
            clean = trial(work / f"clean-{ix}", (NEW,) * 4, binaries)
            row["separate_replay"] = clean
            row["separate_replay_pass"] = all(not o["differences"] for o in clean)
        records.append(row)
    return records


def summary(rows):
    def count(test):
        return sum(bool(test(x)) for x in rows)

    return {
        "sequences": len(rows),
        "any_mismatch": count(lambda x: not x["all_checks_pass"]),
        "mismatch_on_last_read": count(lambda x: x["observations"][-1]["differences"]),
        "old_object_still_resolves_somewhere": count(
            lambda x: x["observations"][-1]["routes"]["old"]
        ),
        "correct_B_route_retained": count(
            lambda x: "B/red/survivor" in x["observations"][-1]["routes"]["old"]
        ),
        "obsolete_A_route_on_last_read": count(
            lambda x: any(r.startswith("A/red/") for r in x["observations"][-1]["routes"]["old"])
        ),
        "clean_replay_all_checks_pass": count(lambda x: x.get("separate_replay_pass")),
    }


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--json"]):
        sys.exit("Usage: python run.py [--json]")
    large = subprocess.run(
        ["go", "run", "-mod=readonly", "../handover.go"],
        check=False,
        cwd=HERE / NEW,
        capture_output=True,
        timeout=1200,
    )
    if large.returncode:
        sys.exit(large.stderr.decode(errors="replace"))
    if json.loads(large.stdout) != json.loads((HERE / "handover.json").read_bytes()):
        sys.exit("The 18,534-hash trial differs from handover.json")
    if not sys.argv[1:]:
        print("18,534 hashes checked. The partial copy lacked the expected 368 routes.")
    with tempfile.TemporaryDirectory(prefix="local-ipni-") as tmp:
        data = run(Path(tmp))
    report = {
        "two_recent_only": summary([d for d in data if OLD not in d["versions"]]),
        "versions_097_and_0110": summary([d for d in data if MID not in d["versions"]]),
        "overall": summary(data),
        "records": data,
    }
    if sys.argv[1:] == ["--json"]:
        print(json.dumps(report, indent=2))
    else:
        print(json.dumps({k: v for k, v in report.items() if k != "records"}, indent=2))
        expected = json.loads((HERE / "results.json").read_text())
        if report != expected:
            sys.exit("Unexpected difference from recorded results. Re-run with --json to inspect.")
        print("Reproduced all 27 histories. Nine retained a stale route. All nine included v0.9.7.")
