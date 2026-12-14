# Checking saved IPNI records

An IPNI context ID can contain arbitrary bytes. A lookup can also contain several providers. This reader compares the provider ID and context bytes first, then reports the retrieval metadata and addresses separately. A different provider cannot satisfy the lookup for the intended copy.

## December 14, 2026 sample

The earlier capture selected 32 publishers from the public directory. Twenty returned usable histories. The reader verified 215 signed advertisements. For 18 positive samples it checked the first multihash in an entry chunk against the recorded lookup.

| Observation | Count |
| --- | ---: |
| Expected provider, context and metadata matched | 18 of 18 |
| Context ID was invalid UTF-8 | 18 of 18 |
| More than one provider answered | 4 of 18 |
| Same address list after sorting | 17 of 18 |
| Removal paired with an earlier listing in the captured history | 0 of 27 |

One lookup returned a different DNS name. [The indexer](https://github.com/ipni/storetheindex/blob/v0.14.1/server/find/server.go#L403-L417) reads the primary provider's addresses from its registry. An address can change after an advertisement is signed. Neither endpoint was tested for reachability.

The 27 removal outcomes remain unknown. The sample was small and nonrandom. It cannot establish network availability or complete coverage for any file.

## Run the reader

From this directory, run the nine self-contained cases with Go 1.27.5.

```sh
go test -mod=readonly -v .
```

[summary.json](summary.json) records the aggregate counts and input SHA-256. The raw public capture includes provider addresses and is excluded from this repository. If you have the original trial's `observations/sample.json`, copy it here as `sample.json` and run the following command.

```sh
go run -mod=readonly . sample.json
```

The reader makes no network requests. The Go toolchain may fetch dependencies on the first build. The reader verifies signed ads and linked entries. Lookup replies remain point-in-time observations.
