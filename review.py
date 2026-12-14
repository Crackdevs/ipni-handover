"""Replay the archived IPNI handovers. No publisher or indexer is started."""

import argparse
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "pilot"))

from archive import require
from audit import both, verify_checksums
from localnet import load
from recordings import EVIDENCE, recording
from run import build_verifier, toolchain


def outcomes(folder):
    # A new key and port change the ad CIDs, even when all block results agree.
    rows = load(folder / "results.json")
    return {k: {key: v for key, v in row.items() if key != "heads"} for k, row in rows.items()}


def check_table(rows):
    with (EVIDENCE / "decisions.csv").open(encoding="utf-8", newline="") as f:
        table = list(csv.reader(f))
    expected = [
        [
            key,
            str(row["any"]),
            str(row["A"]),
            str(row["B"]),
            str(row["verified_B"]),
            row["decision"],
            ", ".join(row["issues"]),
        ]
        for key, row in rows.items()
    ]
    require(
        table[0]
        == [
            "checkpoint",
            "any_route",
            "source_routes",
            "replacement_routes",
            "verified_reads",
            "decision",
            "reason",
        ]
        and table[1:] == expected,
        "decisions.csv differs from the recorded results",
    )


def replay(publisher):
    with recording("windows") as windows, recording("linux") as linux:
        verify_checksums(windows)
        require(
            load(windows / "source-sha256.json") == load(linux / "source-sha256.json"),
            "recordings use different source versions",
        )
        summary = load(windows / "summary.json")
        require(
            summary["status"] == "PASS"
            and not summary["operational_failures"]
            and not summary["unforced_discrepancies"],
            "incomplete Windows audit",
        )
        for name in ("run-1", "run-2"):
            require(
                load(windows / name / "run.json") == summary["runs"][name], "run summary differs"
            )
        require(not both(windows, publisher), "unexpected Windows indexer error")
        print("Windows: both 11-step runs reproduced. Recorded audit PASS.")
        errors = both(linux, publisher)
        require(
            load(linux / "summary.json")["status"] == "HOLD"
            and len(errors) == 4
            and all(
                "netlinkrib" in e and "failed to resolve local interface addresses" in e
                for e in errors
            ),
            "Linux audit differs from the recorded interface errors",
        )
        reference = outcomes(windows / "run-1")
        check_table(reference)
        for folder in (windows / "run-2", linux / "run-1", linux / "run-2"):
            require(outcomes(folder) == reference, "block results differ across runs")
        print(
            "Linux: both 11-step runs reproduced. Recorded audit HOLD (interface enumeration failed at four startups)."
        )
        print("All four runs agree on block routes and hashes. The decision table matches.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--full", action="store_true", help="verify ad signatures with Go and run the field tests"
    )
    modes.add_argument("--quick", action="store_true", help="run the default Python-only replay")
    parser.add_argument(
        "--offline", action="store_true", help="disable Go module downloads for --full"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ipni-review-") as work:
        publisher = None
        if args.full:
            toolchain(Path(work), args.offline)
            publisher = build_verifier(Path(work))
        replay(publisher)
        if publisher:
            print("Verified all 28 signed advertisements and their entry links.", flush=True)
            subprocess.run(
                ["go", "test", "-mod=readonly", "-count=1", "."], cwd=ROOT / "field", check=True
            )
        else:
            print("Use --full to check signatures and run the Go tests.")
    sys.stdout.flush()
    subprocess.run([sys.executable, "-B", "test_pilot.py", "-q"], cwd=ROOT / "pilot", check=True)


if __name__ == "__main__":
    main()
