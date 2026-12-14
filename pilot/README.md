# Run a local handover

From the repository root, use Python 3.10 or later and Go 1.27.5.

```sh
python -B pilot/run.py --out runs/local
```

Choose a new output directory for each run. If you omit `--out`, the launcher creates a timestamped directory under `runs/`. A first build needs the Go module proxy. On Windows x64 the launcher can fetch the pinned Go toolchain using curl and tar. For a fully cached build, add `--offline`.

The process needs permission to open loopback sockets, start child processes and enumerate local network interfaces. It creates two fresh publisher identities for each run. Publisher keys stay in memory. The indexer's private key stays in its temporary directory. The saved configuration excludes it.

## How the test works

1. [archive.py](archive.py) builds a CARv1 file with a DAG-CBOR root, eight raw children and one repeated child. It computes the nine unique block hashes from the CAR independently of the indexer.
2. [publisher.go](publisher.go) runs once per provider. Each instance imports its own copy, signs advertisements with [go-libipni v0.10.0](https://github.com/ipni/go-libipni/tree/v0.10.0) and serves blocks over local HTTP.
3. [experiment.py](experiment.py) announces the ads to [storetheindex v0.14.1](https://github.com/ipni/storetheindex/releases/tag/v0.14.1). The test waits for the provider record to report the expected advertisement CID. An HTTP acknowledgement alone cannot establish ingestion.
4. [checker.py](checker.py) matches each lookup against the provider, context, address and retrieval metadata. It requests each raw block directly from B, hashes the response and compares it with the manifest. It never follows redirects or retries against A.
5. After B passes, the test withdraws A's source listing. It checks that A's unrelated listing survives, reopens the same database, republishes the withdrawn listing and removes it again.

The checker handles the two known peers and fixed CAR layout in this experiment. Unexpected providers, missing evidence or an invalid manifest stop clearance. The [field reader](../field/README.md) handles variable provider lists and binary contexts separately.

## Inspect the output

Start with `summary.json`. Each run has a `results.json` with the decision and per-block evidence, a `responses/` directory with the captured HTTP responses and an `events.jsonl` timeline. The signed advertisements and entry chunks are in `ads/`.

To audit a completed run again with the same source files, run the following from the repository root.

```sh
python -B pilot/run.py --verify runs/local
```

If the suite exits with HOLD, inspect `operational_failure` in `summary.json` and the two indexer logs for each run. A failed audit leaves its evidence in place. Use [the repository replay](../README.md#replay-the-test) to inspect the archived Windows and Linux runs.
