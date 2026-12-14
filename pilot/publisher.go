// One process owns one copy of the CAR. Control commands arrive on stdin.
// HTTP serves signed advertisements, entry chunks and raw blocks on loopback.
package main

import (
	"bufio"
	"bytes"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/ipfs/go-cid"
	car "github.com/ipld/go-car/v2"
	"github.com/ipld/go-ipld-prime"
	"github.com/ipld/go-ipld-prime/codec/dagjson"
	cidlink "github.com/ipld/go-ipld-prime/linking/cid"
	"github.com/ipni/go-libipni/announce/message"
	"github.com/ipni/go-libipni/dagsync/ipnisync"
	"github.com/ipni/go-libipni/ingest/schema"
	"github.com/ipni/go-libipni/metadata"
	ic "github.com/libp2p/go-libp2p/core/crypto"
	"github.com/libp2p/go-libp2p/core/peer"
	ma "github.com/multiformats/go-multiaddr"
	mh "github.com/multiformats/go-multihash"
)

type object = map[string]any

func check(err error) {
	if err != nil {
		panic(err)
	}
}

func require(ok bool) {
	if !ok {
		panic("invalid pilot input or evidence")
	}
}

func emit(v any) { check(json.NewEncoder(os.Stdout).Encode(v)) }

func read(path string) []byte {
	b, err := os.ReadFile(path)
	check(err)
	return b
}

func store(node ipld.Node) cidlink.Link {
	var buf bytes.Buffer
	check(dagjson.Encode(node, &buf))
	c, err := schema.Linkproto.Prefix.Sum(buf.Bytes())
	check(err)
	check(os.WriteFile(filepath.Join("chain", c.String()), buf.Bytes(), 0600))
	return cidlink.Link{Cid: c}
}

func loadCAR() {
	f, err := os.Open("data.car")
	check(err)
	defer f.Close()
	reader, err := car.NewBlockReader(f)
	check(err)
	require(reader.Version == 1 && len(reader.Roots) == 1)
	for {
		b, e := reader.Next()
		if e == io.EOF {
			break
		}
		check(e)
		check(os.WriteFile(filepath.Join("blocks", b.Cid().String()), b.RawData(), 0600))
	}
	ctl := read("control.raw")
	h, err := mh.Sum(ctl, mh.SHA2_256, -1)
	check(err)
	check(os.WriteFile(filepath.Join("blocks", cid.NewCidV1(cid.Raw, h).String()), ctl, 0600))
}

func checkedBlock(dir string, c cid.Cid) []byte {
	b := read(filepath.Join(dir, c.String()))
	h, e := c.Prefix().Sum(b)
	check(e)
	require(h.Equals(c))
	return b
}

// Verify the CID, signature and linked entry chunk before reading the route.
func verify(dir string, name string) object {
	c, e := cid.Decode(name)
	check(e)
	ad, e := schema.BytesToAdvertisement(c, checkedBlock(dir, c))
	check(e)
	check(ad.Validate())
	signer, e := ad.VerifySignature()
	check(e)
	require(signer.String() == ad.Provider)
	prev := ""
	if ad.PreviousID != nil {
		prev = ad.PreviousID.String()
	}
	hashes := []string{}
	entry := ""
	if ad.IsRm {
		require(ad.Entries.String() == schema.NoEntries.String())
	} else {
		entry = ad.Entries.String()
		ec, e := cid.Decode(entry)
		check(e)
		chunk, e := schema.BytesToEntryChunk(ec, checkedBlock(dir, ec))
		check(e)
		require(chunk.Next == nil && len(chunk.Entries) > 0)
		for _, h := range chunk.Entries {
			hashes = append(hashes, h.HexString())
		}
	}
	return object{"cid": name, "previous": prev, "signer": signer.String(), "address": ad.Addresses,
		"context": string(ad.ContextID), "remove": ad.IsRm, "entry": entry, "hashes": hashes, "metadata": ad.Metadata}
}

type command struct {
	Op, Context, CID string
	CIDs             []string
	Remove, Delay    bool
}
type faults struct {
	sync.Mutex
	bad, blocked string
	gate         chan struct{}
	waiting      bool
}

func (f *faults) serveAd(p *ipnisync.Publisher, w http.ResponseWriter, r *http.Request) {
	f.Lock()
	gate := f.gate
	block := gate != nil && r.URL.Path == ipnisync.IPNIPath+"/"+f.blocked
	if block {
		f.waiting = true
	}
	f.Unlock()
	if block {
		fmt.Fprintln(os.Stderr, time.Now().UTC().Format(time.RFC3339Nano), "holding", r.URL.Path)
		select {
		case <-gate:
		case <-r.Context().Done():
			return
		case <-time.After(20 * time.Second):
			http.Error(w, "delay limit", 503)
			return
		}
	}
	p.ServeHTTP(w, r)
}

func (f *faults) raw(w http.ResponseWriter, r *http.Request) {
	name := r.PathValue("cid")
	c, err := cid.Decode(name)
	if err != nil || c.String() != name {
		http.NotFound(w, r)
		return
	}
	b, err := os.ReadFile(filepath.Join("blocks", name))
	if err != nil {
		http.NotFound(w, r)
		return
	}
	f.Lock()
	bad := name == f.bad
	f.Unlock()
	if bad {
		b[0] ^= 1
	}
	w.Header().Set("Content-Type", "application/vnd.ipld.raw")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(b)
}

func main() {
	if len(os.Args) > 1 {
		if len(os.Args) < 4 || os.Args[1] != "verify" {
			fmt.Fprintln(os.Stderr, "usage: publisher verify DIRECTORY AD_CID [AD_CID ...]")
			os.Exit(2)
		}
		for _, name := range os.Args[3:] {
			emit(verify(os.Args[2], name))
		}
		return
	}
	check(os.Mkdir("blocks", 0700))
	check(os.Mkdir("chain", 0700))
	loadCAR()
	key, _, e := ic.GenerateEd25519Key(rand.Reader)
	check(e)
	id, e := peer.IDFromPrivateKey(key)
	check(e)
	ls := cidlink.DefaultLinkSystem()
	ls.StorageReadOpener = func(_ ipld.LinkContext, l ipld.Link) (io.Reader, error) {
		return os.Open(filepath.Join("chain", l.String()))
	}
	listener, e := net.Listen("tcp4", "127.0.0.1:0")
	check(e)
	addr := listener.Addr().String()
	p, e := ipnisync.NewPublisher(ls, key, ipnisync.WithStartServer(false), ipnisync.WithHTTPListenAddrs(addr))
	check(e)
	defer p.Close()
	var fault faults
	mux := http.NewServeMux()
	mux.HandleFunc("GET /ipfs/{cid}", fault.raw)
	mux.HandleFunc("GET "+ipnisync.IPNIPath+"/", func(w http.ResponseWriter, r *http.Request) { fault.serveAd(p, w, r) })
	server := &http.Server{ReadHeaderTimeout: 4 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(os.Stderr, time.Now().UTC().Format(time.RFC3339Nano), r.Method, r.URL.RequestURI())
		mux.ServeHTTP(w, r)
	})}
	go func() {
		if err := server.Serve(listener); err != http.ErrServerClosed {
			check(err)
		}
	}()
	defer server.Close()
	address := p.Addrs()[0].String()
	annAddr, e := ma.NewMultiaddr(address + "/p2p/" + id.String())
	check(e)
	md, e := (metadata.IpfsGatewayHttp{}).MarshalBinary()
	check(e)
	emit(object{"id": id.String(), "address": address, "port": listener.Addr().(*net.TCPAddr).Port, "metadata": md, "pid": os.Getpid()})
	var previous ipld.Link
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		var cmd command
		check(json.Unmarshal(sc.Bytes(), &cmd))
		switch cmd.Op {
		case "ad":
			ad := schema.Advertisement{
				PreviousID: previous,
				Provider:   id.String(),
				Addresses:  []string{address},
				ContextID:  []byte(cmd.Context),
				Metadata:   md,
				Entries:    schema.NoEntries,
				IsRm:       cmd.Remove,
			}
			require(cmd.Remove == (len(cmd.CIDs) == 0))
			if !cmd.Remove {
				var chunk schema.EntryChunk
				for _, s := range cmd.CIDs {
					c, err := cid.Decode(s)
					check(err)
					checkedBlock("blocks", c)
					chunk.Entries = append(chunk.Entries, c.Hash())
				}
				node, err := chunk.ToNode()
				check(err)
				ad.Entries = store(node)
			}
			check(ad.Sign(key))
			node, err := ad.ToNode()
			check(err)
			link := store(node)
			receipt := verify("chain", link.String())
			if cmd.Delay {
				fault.Lock()
				fault.blocked = link.String()
				fault.gate = make(chan struct{})
				fault.waiting = false
				fault.Unlock()
			}
			p.SetRoot(link.Cid)
			previous = link
			msg := message.Message{Cid: link.Cid}
			msg.SetAddrs([]ma.Multiaddr{annAddr})
			emit(object{"ad": receipt, "announce": msg})
		case "corrupt":
			fault.Lock()
			fault.bad = cmd.CID
			fault.Unlock()
			emit(object{"corrupt": cmd.CID})
		case "pending":
			fault.Lock()
			waiting := fault.waiting
			fault.Unlock()
			emit(object{"waiting": waiting})
		case "release":
			fault.Lock()
			require(fault.waiting)
			close(fault.gate)
			fault.gate = nil
			fault.waiting = false
			fault.Unlock()
			emit(object{"released": true})
		default:
			panic("unknown publisher command")
		}
	}
	check(sc.Err())
}
