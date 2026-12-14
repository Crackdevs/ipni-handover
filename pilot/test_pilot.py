"""Mutate copies of successful observations. No service or network access."""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from archive import derive, generate
from checker import evaluate
from experiment import run
from localnet import load
from recordings import recording


class FailClosed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sample = os.environ.get("PILOT_SAMPLE")
        if sample:
            cls.sample = Path(sample)
        else:
            stack = ExitStack()
            cls.addClassCleanup(stack.close)
            cls.sample = stack.enter_context(recording("windows")) / "run-1"

    def setUp(self):
        path = self.sample
        self.car = (path / "data.car").read_bytes()
        self.manifest = load(path / "manifest.json")
        self.setup = load(path / "setup.json")
        self.snapshot = load(path / "responses" / "04-ready.json")
        self.heads = load(path / "results.json")["04-ready"]["heads"]
        self.root = self.manifest["root"]
        self.assertEqual(self.verdict()["decision"], "READY")

    def verdict(self, retired=False):
        return evaluate(
            self.car,
            self.manifest,
            self.setup["publishers"],
            self.setup["finder"],
            self.setup["control"],
            self.snapshot,
            self.heads,
            retired,
        )

    def hold(self):
        self.assertEqual(self.verdict()["decision"], "HOLD")

    def test_archive_digest_and_duplicate(self):
        self.assertEqual(self.car, generate())
        self.assertEqual((self.manifest["sections"], self.manifest["unique"]), (10, 9))
        with self.assertRaises(ValueError):
            derive(self.car[:-1])
        self.car = self.car[:-1] + bytes([self.car[-1] ^ 1])
        self.hold()

    def test_no_manifest(self):
        self.manifest = None
        self.hold()

    def test_truncated_manifest(self):
        self.manifest["blocks"].pop()
        self.hold()

    def test_missing_route_reply(self):
        del self.snapshot["find"][self.root]
        self.hold()

    def test_missing_body(self):
        del self.snapshot["direct_B"][self.root]["body"]
        self.hold()

    def test_timeout_reply(self):
        self.snapshot["direct_B"][self.root]["status"] = 504
        self.hold()

    def test_timeout_aborts_live_run(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("experiment.publisher", side_effect=TimeoutError("test")),
        ):
            out = Path(tmp) / "case"
            with self.assertRaises(TimeoutError):
                run(out, None, None)
            report = load(out / "run.json")
            self.assertEqual(report["outcome"], "HOLD")
            self.assertIn("TimeoutError", report["operational_failure"])

    def test_wrong_endpoint_even_if_bytes_match(self):
        self.snapshot["direct_B"][self.root]["port"] = self.setup["publishers"]["A"]["port"]
        self.hold()

    def test_redirect(self):
        self.snapshot["direct_B"][self.root]["status"] = 302
        self.hold()

    def test_wrong_context(self):
        reply = self.snapshot["find"][self.root]
        data = json.loads(reply["body"])
        data["MultihashResults"][0]["ProviderResults"][0]["ContextID"] = "eA=="
        reply["body"] = json.dumps(data)
        self.hold()

    def test_stale_provider_receipt(self):
        self.heads["B"] = self.heads["A"]
        self.hold()

    def test_different_publisher(self):
        reply = self.snapshot["registry"]["B"]
        data = json.loads(reply["body"])
        data["Publisher"]["ID"] = self.setup["publishers"]["A"]["id"]
        reply["body"] = json.dumps(data)
        self.hold()

    def test_corrupted_body_with_good_route(self):
        self.snapshot["direct_B"][self.root]["body"] = "eA=="
        self.hold()
        self.assertEqual(self.verdict()["verified_B"], 8)

    def test_no_unrelated_listing(self):
        del self.snapshot["control"]
        self.hold()

    def test_still_present(self):
        self.assertEqual(self.verdict(retired=True)["decision"], "HOLD")

    def test_wrong_hash_in_reply(self):
        reply = self.snapshot["find"][self.root]
        data = json.loads(reply["body"])
        data["MultihashResults"][0]["Multihash"] = "eA=="
        reply["body"] = json.dumps(data)
        self.hold()

    def test_empty_routes(self):
        reply = self.snapshot["find"][self.root]
        data = json.loads(reply["body"])
        data["MultihashResults"][0]["ProviderResults"] = []
        reply["body"] = json.dumps(data)
        self.hold()


if __name__ == "__main__":
    unittest.main(verbosity=2)
