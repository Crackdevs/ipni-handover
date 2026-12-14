# IPNI handover checks

When a file moves from provider A to provider B, a lookup can still succeed because A answers it. What happens when A withdraws its listing?

In this local test, B served the root and held all nine blocks. The InterPlanetary Network Indexer (IPNI) listed B for only seven. A covered the two gaps. The checker identified both missing routes before A withdrew its listing.

## Replay the test

Run this from the repository root with Python 3.10 or later. It works offline and uses only the standard library.

```sh
python -B review.py
```

The command checks the archive hashes, reconstructs each decision from the recorded responses, compares all four runs and runs 17 regression tests. Use `python3` if that is the name of your Python executable. Leave the two ZIPs in [evidence](evidence/) compressed.

## What changed the decision

| Test condition | Found through A or B | Listed on B | Correct reads from B | Decision |
| --- | ---: | ---: | ---: | --- |
| Two children omitted from B's advertisement | 9/9 | 7/9 | 9/9 | HOLD |
| B's routes repaired, one response corrupted | 9/9 | 9/9 | 8/9 | HOLD |
| B's routes and responses verified | 9/9 | 9/9 | 9/9 | READY |
| A signed a removal but withheld it | 9/9 | 9/9 | 9/9 | HOLD |
| The indexer processed A's removal | 9/9 | 9/9 | 9/9 | WITHDRAWAL_CONFIRMED |

Both Windows runs passed the full audit. Both Linux runs produced the same 11 decisions, but their audit returned **HOLD** because the host blocked network interface enumeration. The replay checks that the recorded failure is still visible.

[All 11 decisions](evidence/decisions.csv) · [Missing hashes, restart and audit details](evidence/README.md)

## Run with Go

| Command | What it checks |
| --- | --- |
| `python -B review.py --full` | Verifies the 28 signed advertisements and their entry links. Also runs nine tests for binary contexts and multiple providers. |
| `python -B pilot/run.py` | Starts two publishers and a local indexer twice, records the responses and audits the new runs. |
| `python -B replay/run.py` | Repeats the earlier 18,534-hash test and 27 database version combinations. |

Use Go 1.27.5 on your PATH. On Windows x64, the first two commands can download a checksum-verified copy of Go to a temporary folder. A first build may download pinned modules. With Go installed and the modules cached, add `--offline` to either of those commands.

## Scope

The [pilot](pilot/README.md) uses signed IPNI advertisements, a released indexer and a synthetic CAR file. The omissions, corrupt response and delayed announcements were deliberate. A local HTTP handler served the blocks. No storage deal was created, no provider data was deleted and no customer traffic was measured.

The [public record analysis](field/README.md) and [database replay](replay/README.md) are separate experiments. Neither measures how often a handover fails on the public network.

Maintained by [Crackdevs](https://github.com/Crackdevs).
