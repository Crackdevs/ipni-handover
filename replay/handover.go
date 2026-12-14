// Offline model of a migration. All identities, hashes, contexts and data are synthetic.
// The two block counts are based on the operator's description in Curio issue 1532.
package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime/debug"
	"strconv"

	indexer "github.com/ipni/go-indexer-core"
	"github.com/ipni/go-indexer-core/store/pebble"
	"github.com/libp2p/go-libp2p/core/peer"
	mh "github.com/multiformats/go-multihash"
)

const (
	prefix = 18166
	total  = prefix + 368
)

func check(e error) {
	if e != nil {
		panic(e)
	}
}

func mult(s string) mh.Multihash {
	b, e := mh.Sum([]byte("filecoin-synthetic-migration/"+s), mh.SHA2_256, -1)
	check(e)
	return b
}

type Result struct {
	Step                 string
	Expected             int
	AnyRoute             int
	SourceRoutes         int
	ReplacementRoutes    int
	MissingReplacement   int
	FirstMissingOneBased int
	MissingEverywhere    int
	ExtraRows            int
	Decision             string
}
type Report struct {
	Core    string
	Input   string
	Results []Result
}

func main() {
	dir, e := os.MkdirTemp("", "ipni-local-handover-")
	check(e)
	defer os.RemoveAll(dir)
	inf, ok := debug.ReadBuildInfo()
	if !ok {
		panic("no build info")
	}
	out := Report{Input: "Synthetic partial-index control. The missing entries were intentionally omitted."}
	for _, m := range inf.Deps {
		if m.Path == "github.com/ipni/go-indexer-core" {
			out.Core = m.Version
		}
	}
	if out.Core != "v0.11.0" {
		panic("run from replay/v0.11.0")
	}
	a := peer.ID(mult("first-provider"))
	b := peer.ID(mult("replacement-provider"))
	source := indexer.Value{ProviderID: a, ContextID: []byte("source-group"), MetadataBytes: []byte{0xa0, 0x12, 0}}
	target := indexer.Value{ProviderID: b, ContextID: []byte("target-group"), MetadataBytes: []byte{0xa0, 0x12, 0}}
	ids := make([]mh.Multihash, total)
	for i := range ids {
		ids[i] = mult(strconv.Itoa(i + 1))
	}
	for _, mode := range []string{"partial", "complete"} {
		store, err := pebble.New(filepath.Join(dir, mode), nil)
		check(err)
		record := func(step string, retired bool) {
			check(store.Flush())
			r := Result{Step: step, Expected: total}
			for i, id := range ids {
				rows, _, er := store.Get(id)
				check(er)
				if len(rows) > 0 {
					r.AnyRoute++
				} else {
					r.MissingEverywhere++
				}
				hasA, hasB := false, false
				for _, row := range rows {
					if row.ProviderID == a && string(row.ContextID) == "source-group" && !hasA {
						hasA = true
						r.SourceRoutes++
					} else if row.ProviderID == b && string(row.ContextID) == "target-group" && !hasB {
						hasB = true
						r.ReplacementRoutes++
					} else {
						r.ExtraRows++
					}
				}
				if !hasB {
					r.MissingReplacement++
					if r.FirstMissingOneBased == 0 {
						r.FirstMissingOneBased = i + 1
					}
				}
			}
			r.Decision = "HOLD"
			if r.MissingReplacement == 0 && r.ExtraRows == 0 {
				if !retired && r.SourceRoutes == total {
					r.Decision = "ROUTES_READY"
				}
				if retired && r.SourceRoutes == 0 {
					r.Decision = "WITHDRAWAL_CONFIRMED"
				}
			}
			out.Results = append(out.Results, r)
		}
		check(store.Put(source, ids...))
		check(store.Put(target, ids[:prefix]...))
		if mode == "complete" {
			check(store.Put(target, ids[prefix:]...))
		}
		record(mode+" replacement before retirement", false)
		// Both branches operate entirely in a disposable local store.
		check(store.RemoveProviderContext(a, source.ContextID))
		record(mode+" replacement after simulated retirement", true)
		check(store.Close())
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	check(enc.Encode(out))
}
