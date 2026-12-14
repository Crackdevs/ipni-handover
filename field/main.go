// Check a saved IPNI chain and its lookup responses without contacting providers.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/ipfs/go-cid"
	"github.com/ipni/go-libipni/find/model"
	"github.com/ipni/go-libipni/ingest/schema"
)

type Capture struct {
	Source string
	Body   []byte
}
type Record struct {
	Capture
	Entry  *Capture
	Lookup *Capture
}
type Chain struct {
	ID, Tip string
	Ads     []Record
}
type Set struct{ Chains []Chain }
type Key struct{ Provider, Context string }
type Summary struct {
	SourceSHA256                                                               string
	NonUTF8Contexts, MetadataMatches, ExactAddressSets, AddressSetDifferences  int
	MaxProviders                                                               int
	Selected, WithRecords, VerifiedAds, RemovalAds, PublishersWithRemoval      int
	RemovalWithEarlierAdd, MatchedLookups, LookupSamples, MultiProviderLookups int
}

func check(e error) {
	if e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
}

func must(ok bool, s string) {
	if !ok {
		fmt.Fprintln(os.Stderr, s)
		os.Exit(1)
	}
}

func validateCID(id string, b Capture) cid.Cid {
	c, e := cid.Decode(id)
	check(e)
	hash, e := c.Prefix().Sum(b.Body)
	check(e)
	must(c.Equals(hash) && strings.HasSuffix(b.Source, "/"+id), "CID or link mismatch")
	return c
}

// Match an exact provider and byte context. Extra providers are irrelevant.
// A change of address needs review. It cannot prove a failed retrieval.
func compare(ad schema.Advertisement, mr model.MultihashResult) (int, bool, bool, bool) {
	providers := map[string]bool{}
	hits := 0
	meta, address := false, false
	for _, v := range mr.ProviderResults {
		if v.Provider == nil || v.Provider.ID == "" {
			return 0, false, false, false
		}
		id := v.Provider.ID.String()
		providers[id] = true
		if id != ad.Provider || !bytes.Equal(v.ContextID, ad.ContextID) {
			continue
		}
		hits++
		meta = bytes.Equal(v.Metadata, ad.Metadata)
		wanted := slices.Clone(ad.Addresses)
		got := make([]string, 0, len(v.Provider.Addrs))
		for _, a := range v.Provider.Addrs {
			got = append(got, a.String())
		}
		slices.Sort(wanted)
		slices.Sort(got)
		address = len(wanted) > 0 && slices.Equal(wanted, got)
	}
	return len(providers), hits == 1, hits == 1 && meta, hits == 1 && address
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: go run . PATH_TO_SAMPLE_JSON")
		os.Exit(2)
	}
	raw, e := os.ReadFile(os.Args[1])
	check(e)
	var input Set
	check(json.Unmarshal(raw, &input))
	var sum Summary
	must(len(input.Chains) > 0, "the capture has no chains")
	sum.SourceSHA256 = fmt.Sprintf("%x", sha256.Sum256(raw))
	sum.Selected = len(input.Chains)
	for _, ch := range input.Chains {
		if len(ch.Ads) == 0 {
			continue
		}
		sum.WithRecords++
		next := ch.Tip
		removed := map[Key]bool{}
		for _, rec := range ch.Ads {
			ad, e := schema.BytesToAdvertisement(validateCID(next, rec.Capture), rec.Body)
			check(e)
			check(ad.Validate())
			signer, e := ad.VerifySignature()
			check(e)
			must(signer.String() == ch.ID, "signer does not match recorded publisher")
			sum.VerifiedAds++
			if ad.PreviousID != nil {
				next = ad.PreviousID.String()
			} else {
				next = ""
			}
			k := Key{ad.Provider, string(ad.ContextID)}
			if ad.IsRm {
				sum.RemovalAds++
				removed[k] = false
				must(rec.Entry == nil && rec.Lookup == nil, "removal has a positive sample")
				continue
			}
			if matched, ok := removed[k]; ok && !matched {
				sum.RemovalWithEarlierAdd++
				removed[k] = true
			}
			if rec.Entry == nil && rec.Lookup == nil {
				continue
			}
			must(rec.Entry != nil && rec.Lookup != nil, "incomplete lookup")
			entry, e := schema.BytesToEntryChunk(validateCID(ad.Entries.String(), *rec.Entry), rec.Entry.Body)
			check(e)
			var result model.FindResponse
			check(json.Unmarshal(rec.Lookup.Body, &result))
			must(len(entry.Entries) > 0 && len(result.MultihashResults) == 1, "invalid entry count")
			mr := result.MultihashResults[0]
			must(bytes.Equal(entry.Entries[0], mr.Multihash), "lookup does not use first entry")
			must(rec.Lookup.Source == "https://cid.contact/cid/"+cid.NewCidV1(cid.Raw, mr.Multihash).String(), "wrong lookup URL")
			sum.LookupSamples++
			n, match, meta, sameAddresses := compare(ad, mr)
			if !utf8.Valid(ad.ContextID) {
				sum.NonUTF8Contexts++
			}
			sum.MaxProviders = max(sum.MaxProviders, n)
			if match {
				sum.MatchedLookups++
			}
			if meta {
				sum.MetadataMatches++
			}
			if sameAddresses {
				sum.ExactAddressSets++
			} else if match {
				sum.AddressSetDifferences++
			}
			if n > 1 {
				sum.MultiProviderLookups++
			}
		}
		if len(removed) > 0 {
			sum.PublishersWithRemoval++
		}
	}
	must(sum.VerifiedAds > 0, "no signed advertisements in the capture")
	report, e := json.MarshalIndent(sum, "", "  ")
	check(e)
	fmt.Println(string(report))
}
