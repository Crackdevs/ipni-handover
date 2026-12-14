package main

import (
	"testing"

	"github.com/ipni/go-libipni/find/model"
	"github.com/ipni/go-libipni/ingest/schema"
	"github.com/libp2p/go-libp2p/core/peer"
	ma "github.com/multiformats/go-multiaddr"
)

func TestRoute(t *testing.T) {
	p := peer.ID("replacement")
	a := ma.StringCast("/ip4/127.0.0.1/tcp/1010/http")
	b := ma.StringCast("/ip4/127.0.0.1/tcp/2020/http")
	ad := schema.Advertisement{Provider: p.String(), ContextID: []byte{0xff, 0, 0xad},
		Addresses: []string{a.String(), b.String()}, Metadata: []byte{99}}
	correct := model.ProviderResult{Provider: &peer.AddrInfo{ID: p, Addrs: []ma.Multiaddr{b, a}},
		ContextID: ad.ContextID, Metadata: ad.Metadata}
	other := correct
	other.Provider = &peer.AddrInfo{ID: peer.ID("extra"), Addrs: []ma.Multiaddr{b, a}}
	changed := correct
	changed.Provider = &peer.AddrInfo{ID: p, Addrs: []ma.Multiaddr{a}}
	wrongContext := correct
	wrongContext.ContextID = []byte{0xfe, 0, 0xad}
	wrongMetadata := correct
	wrongMetadata.Metadata = []byte{88}
	for _, tt := range []struct {
		name                  string
		rows                  []model.ProviderResult
		n                     int
		pair, meta, addresses bool
	}{
		{"binary context and reordered addresses", []model.ProviderResult{correct}, 1, true, true, true},
		{"third party present", []model.ProviderResult{other, correct}, 2, true, true, true},
		{"no substitute", []model.ProviderResult{other}, 1, false, false, false},
		{"different context", []model.ProviderResult{wrongContext}, 1, false, false, false},
		{"ambiguous pair", []model.ProviderResult{correct, correct}, 1, false, false, false},
		{"endpoint changed", []model.ProviderResult{changed}, 1, true, true, false},
		{"metadata changed", []model.ProviderResult{wrongMetadata}, 1, true, false, true},
		{"no providers", nil, 0, false, false, false},
		{"missing provider", []model.ProviderResult{{}}, 0, false, false, false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			n, pair, meta, addresses := compare(ad, model.MultihashResult{ProviderResults: tt.rows})
			if n != tt.n || pair != tt.pair || meta != tt.meta || addresses != tt.addresses {
				t.Fatalf("got %d %t %t %t", n, pair, meta, addresses)
			}
		})
	}
}
