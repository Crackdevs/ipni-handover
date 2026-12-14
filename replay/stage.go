// This binary only opens the temporary test directory created by the Python driver.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime/debug"
	"sort"

	indexer "github.com/ipni/go-indexer-core"
	"github.com/ipni/go-indexer-core/store/pebble"
	"github.com/libp2p/go-libp2p/core/peer"
	mh "github.com/multiformats/go-multihash"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func digest(s string) mh.Multihash {
	m, err := mh.Sum([]byte("ipni-route-trial/"+s), mh.SHA2_256, -1)
	check(err)
	return m
}

func main() {
	if len(os.Args) != 3 {
		panic("invoke through run.py")
	}
	dir := os.Args[1]
	step := os.Args[2]
	marker, err := os.ReadFile(filepath.Join(dir, "trial.marker"))
	check(err)
	if string(marker) != "temporary IPNI trial" {
		panic("unexpected directory")
	}
	info, ok := debug.ReadBuildInfo()
	if !ok {
		panic("missing build info")
	}
	version := ""
	for _, m := range info.Deps {
		if m.Path == "github.com/ipni/go-indexer-core" {
			version = m.Version
		}
	}
	a := peer.ID(digest("independent-a"))
	b := peer.ID(digest("independent-b"))
	s, err := pebble.New(filepath.Join(dir, "synthetic"), nil)
	check(err)
	val := func(id peer.ID, ct, metadata string) indexer.Value {
		return indexer.Value{ProviderID: id, ContextID: []byte(ct), MetadataBytes: []byte(metadata)}
	}
	switch step {
	case "publish":
		check(s.Put(val(a, "red", "first"), digest("old"), digest("common")))
		check(s.Put(val(b, "red", "survivor"), digest("old"), digest("second")))
		check(s.Put(val(a, "blue", "unrelated"), digest("other")))
	case "withdraw":
		check(s.RemoveProviderContext(a, []byte("red")))
	case "republish":
		check(s.Put(val(a, "red", "next"), digest("common"), digest("new")))
	case "read":
	default:
		panic("unknown step")
	}
	check(s.Flush())
	routes := map[string][]string{}
	for _, object := range []string{"old", "new", "common", "other", "second"} {
		rows, _, err := s.Get(digest(object))
		check(err)
		targets := []string{}
		for _, v := range rows {
			id := ""
			switch v.ProviderID {
			case a:
				id = "A"
			case b:
				id = "B"
			default:
				panic("unexpected provider")
			}
			targets = append(targets, fmt.Sprintf("%s/%s/%s", id, v.ContextID, v.MetadataBytes))
		}
		sort.Strings(targets)
		routes[object] = targets
	}
	check(s.Close())
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{"step": step, "version": version, "routes": routes}))
}
