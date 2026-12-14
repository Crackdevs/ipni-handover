# Database replay

These experiments use temporary Pebble databases and synthetic multihashes. They exercise the storage layer directly. The [handover pilot](../pilot/README.md) separately tests IPNI announcements, ingestion and block reads.

From the repository root, with Go 1.27.5 on PATH, run both experiments with `python -B replay/run.py`. The script compares the new results with the checked-in JSON files. The first build may download modules.

## Incomplete replacement

[handover.go](handover.go) inserts 18,534 hashes for A and deliberately leaves 368 out of B. With A present, all 18,534 lookups succeed. After A's context is removed, 368 hashes have no route. A second branch adds the missing B routes before removing A. All 18,534 remain discoverable.

The counts came from [Curio issue 1532](https://github.com/filecoin-project/curio/issues/1532). The experiment models the consequences of an incomplete replacement. It does not reproduce Curio's indexing error. See [the four observations](handover.json).

## Reusing a context after withdrawal

[stage.go](stage.go) publishes a listing, removes it and reuses the same context for a different set of hashes. Each operation can run on go-indexer-core v0.9.7, v0.10.0 or v0.11.0. The final read always uses v0.11.0.

Nine of the 27 histories retained the withdrawn route for the old object. All nine involved v0.9.7. The eight histories using only v0.10.0 and v0.11.0 passed. Every history retained the other provider. Repeating the nine affected histories in fresh v0.11.0 databases produced the expected routes.

Some sequences deliberately downgrade the database writer. These results do not identify the version used by a public indexer or establish an active service fault.

[Version matrix](matrix.csv) · [Per-operation results](results.json) · [Upstream context reuse change](https://github.com/ipni/go-indexer-core/pull/270)
