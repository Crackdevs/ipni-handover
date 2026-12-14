# Handover results

Four runs on December 14, 2026 produced the same decisions. Each run had two fresh provider identities, a fresh index and the same nine-block archive.

| Checkpoint | A routes | B routes | Verified B reads | Decision |
| --- | ---: | ---: | ---: | --- |
| B omits two children | 9 | 7 | 9 | HOLD |
| Indexer fetch of B's repair paused | 9 | 7 | 9 | HOLD |
| B returns one incorrect block | 9 | 9 | 8 | HOLD |
| Repair complete | 9 | 9 | 9 | READY |
| A withholds the signed removal | 9 | 9 | 9 | HOLD |
| Indexer processes the removal | 0 | 9 | 9 | WITHDRAWAL_CONFIRMED |
| Repeat lookup | 0 | 9 | 9 | WITHDRAWAL_CONFIRMED |
| Restart on the same database | 0 | 9 | 9 | WITHDRAWAL_CONFIRMED |
| A advertises the source again | 9 | 9 | 9 | HOLD |
| Indexer processes the second removal | 0 | 9 | 9 | WITHDRAWAL_CONFIRMED |
| Final lookup | 0 | 9 | 9 | WITHDRAWAL_CONFIRMED |

All nine blocks had at least one route throughout. The separate control listing on A survived every checkpoint. The indexer result cache was off. Repeat lookups followed a one-second wait. These timings tell us nothing about public cache expiry.

## Which routes were missing?

The following two multihashes were deliberately left out of B's first advertisement. The checker identified them from the CAR and the lookup responses. The repair used the checker's output.

```text
1220e0a39a9d5a7dc4b7636bc47da86ab6a344c1e632742582d6e12688cfea5b96a8
122089491b66f041d7b096d9cd89a3b34bc2946b0b3f9bad9164434dc9a097254fc9
```

## Reading the audit status

A checkpoint marked HOLD means the checker would pause that handover. The overall audit separately checks whether the experiment ran as intended.

- **Windows — PASS.** The [original Windows archive](windows.zip) includes both runs, the ten source files identified by the run and the original execution log. Its embedded instructions describe the recording environment. Use the [current commands](../README.md#replay-the-test) for this checkout.
- **Linux — HOLD.** The [Linux archive](linux.zip) contains both runs. At all four indexer starts, libp2p logged `failed to resolve local interface addresses` with `netlinkrib` error 1. The strict audit stopped on those errors after both runs finished. Replaying the observations does not change that status.

[review.py](../review.py) checks the [archive digests](SHA256SUMS) before extracting temporary copies. It uses the current code to recompute each block result and check the [decision table](decisions.csv). It never runs the archived code. With `--full`, it also verifies each advertisement signature and checks its linked entry chunk where present.
