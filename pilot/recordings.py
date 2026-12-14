"""Unpack a pinned recording in a temporary folder. Never import its source."""

import tempfile
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

from archive import require
from localnet import load, sha

EVIDENCE = Path(__file__).resolve().parent.parent / "evidence"


def source_hashes(directory):
    return {
        p.name: sha(p)
        for p in sorted(directory.iterdir())
        if p.is_file() and p.suffix in (".py", ".go", ".mod", ".sum")
    }


@contextmanager
def recording(name):
    require(name in ("windows", "linux"), "unknown recording")
    path = EVIDENCE / (name + ".zip")
    lines = (EVIDENCE / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    require(lines.count(f"{sha(path)}  {path.name}") == 1, f"digest mismatch for {path.name}")
    with tempfile.TemporaryDirectory(prefix="ipni-recording-") as tmp, ZipFile(path) as archive:
        root = Path(tmp)
        for item in archive.infolist():
            target = (root / item.filename).resolve()
            require(target.is_relative_to(root) and not target.exists(), "invalid recording member")
            archive.extract(item, root)
        if name == "windows":
            folder = root / "pilot" / "evidence"
            require(
                source_hashes(folder.parent) == load(folder / "source-sha256.json"),
                "archived source digest mismatch",
            )
        else:
            folder = root
        yield folder
