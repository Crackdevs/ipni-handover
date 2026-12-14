"""Small, fixed CARv1 profile. Root is a DAG-CBOR list of CIDv1 raw links."""

import base64
import hashlib


def require(condition, message):
    if not condition:
        raise ValueError(message)


def varint(n):
    return bytes([n]) if n < 128 else bytes([128 | (n & 127)]) + varint(n >> 7)


def frame(payload):
    return varint(len(payload)) + payload


def cid(data, codec=0x55):
    return bytes([1, codec, 0x12, 32]) + hashlib.sha256(data).digest()


def text(c):
    return "b" + base64.b32encode(c).decode().rstrip("=").lower()


def link(c):
    return b"\xd8\x2a\x58\x25\x00" + c


def header(root):
    return b"\xa2\x65roots\x81" + link(root) + b"\x67version\x01"


def generate():
    leaves = [(f"Local handover specimen / {n:02d}\n" * (n + 2)).encode() for n in range(8)]
    ids = [cid(b) for b in leaves]
    node = bytes([0x80 + len(ids)]) + b"".join(map(link, ids))
    root = cid(node, 0x71)
    # Include one duplicate section to exercise deduplication by multihash.
    return (
        frame(header(root))
        + frame(root + node)
        + b"".join(frame(cid(b) + b) for b in leaves + leaves[:1])
    )


def frames(data):
    offset = 0
    while offset < len(data):
        start, size = offset, 0
        for shift in range(0, 35, 7):
            require(offset < len(data), "truncated length")
            b = data[offset]
            offset += 1
            size |= (b & 127) << shift
            if b < 128:
                break
        require(
            0 < size <= len(data) - offset and data[start:offset] == varint(size),
            "noncanonical or truncated CAR section",
        )
        yield data[offset : offset + size]
        offset += size


def entry(c):
    return {"cid": text(c), "multihash": c[2:].hex()}


def derive(data):
    """Read the manifest from the CAR and verify each block linked by the root."""
    sections = list(frames(data))
    require(len(sections) >= 4, "missing archive or children")
    root = sections[1][:36]
    require(root[:4] == b"\x01\x71\x12\x20" and sections[0] == header(root), "bad root")
    blocks = {}
    for section in sections[1:]:
        c, body = section[:36], section[36:]
        require(body and c == cid(body, 0x71 if c == root else 0x55), "bad block")
        require(blocks.setdefault(c, body) == body, "conflicting section")
    node = blocks[root]
    count = node[0] - 0x80
    require(2 <= count < 24 and len(node) == 1 + 41 * count, "bad DAG list")
    children = [node[6 + 41 * i : 42 + 41 * i] for i in range(count)]
    require(
        node[1:] == b"".join(map(link, children)) and set(children) == set(blocks) - {root},
        "missing child or unrelated section",
    )
    require(len({c[2:] for c in blocks}) == len(blocks), "ambiguous multihash")
    return {
        "car_sha256": hashlib.sha256(data).hexdigest(),
        "root": text(root),
        "sections": len(sections) - 1,
        "unique": len(blocks),
        "blocks": [entry(c) for c in blocks],
    }
