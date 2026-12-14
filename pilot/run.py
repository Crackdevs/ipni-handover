"""Run two isolated IPNI handovers or audit a run saved by this checkout."""

import argparse
import contextlib
import json
import os
import platform
import shutil
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

from archive import require
from audit import inventory, verify_checksums, verify_clean_runs
from experiment import run
from localnet import load, save, sha, utc
from recordings import source_hashes

HERE = Path(__file__).resolve().parent
GO = "go1.27.5"
WIN_ZIP = "d32fac0b088b92c35df5c230fd5e8a71f3b68c5196c5c53dd349cbcb989e1847"
WIN_GO = "cd2b16395b939317e74e2237612ebd7a95cca6d423427f71905fb26341cdb109"
STI = "github.com/ipni/storetheindex@v0.14.1"
MODULE_SUM = "h1:wiudJbjAl0GIHubKhsqMaaHSkjMIE8ptr6qpCAkBDyY="
MOD_FILE_SUM = "h1:v0aV3v+jLZq9LhT6O8YwWL9XViFgjA0SHcoKB7K81xc="
FLAGS = ["-buildvcs=false", "-trimpath", "-mod=readonly"]
SUFFIX = ".exe" if os.name == "nt" else ""
PYTHON = sys.executable


class Tee:
    def __init__(self, stream, log):
        self.stream, self.log = stream, log

    def write(self, text):
        self.stream.write(text)
        self.log.write(text)
        self.flush()
        return len(text)

    def flush(self):
        self.stream.flush()
        self.log.flush()


def command(args, cwd=HERE, *, label=None, timeout=1800, quiet=False, env=None):
    print(label or "$ " + " ".join(str(a) for a in args), flush=True)
    result = sp.run(
        args,
        check=False,
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.stderr:
        print(result.stderr, end="")
    if not quiet or result.returncode:
        print(result.stdout, end="")
    require(result.returncode == 0, f"command failed (exit {result.returncode})")
    return result.stdout


def toolchain(tmp, offline):
    os.environ.update(
        GOENV="off",
        GOWORK="off",
        GOTOOLCHAIN="local",
        GOTELEMETRY="off",
        GOPROXY="off" if offline else "https://proxy.golang.org",
        GOSUMDB="sum.golang.org",
        GOPRIVATE="",
        GONOSUMDB="",
        GONOPROXY="",
        GOFLAGS="-buildvcs=false -trimpath",
        CGO_ENABLED="0",
        GOMAXPROCS="6",
    )
    for key in ("GOOS", "GOARCH", "GOROOT", "GOEXPERIMENT"):
        os.environ.pop(key, None)
    installed = shutil.which("go")
    if installed and GO in sp.check_output([installed, "version"], text=True).split():
        return command(["go", "version"]).strip()
    require(
        not offline and os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64"),
        "Install Go 1.27.5 and put its bin directory on PATH.",
    )
    print("Downloading Go 1.27.5 for Windows x64 to the temporary build directory.")
    url = "https://go.dev/dl/go1.27.5.windows-amd64.zip"
    command(["curl.exe", "-fsSL", "--retry", "2", url, "-o", "go.zip"], tmp)
    require(sha(tmp / "go.zip") == WIN_ZIP, "Go archive checksum mismatch")
    command(["tar.exe", "-xf", "go.zip"], tmp)
    bindir = tmp / "go" / "bin"
    require(sha(bindir / "go.exe") == WIN_GO, "Go binary checksum mismatch")
    os.environ["PATH"] = str(bindir) + os.pathsep + os.environ["PATH"]
    version = command(["go", "version"]).strip()
    require(GO in version.split(), "This experiment uses Go 1.27.5.")
    return version


def build_verifier(tmp):
    pub = tmp / ("publisher" + SUFFIX)
    command(["go", "build", *FLAGS, "-o", pub, "."], label="Build the IPNI signature verifier")
    return pub


def build(tmp, evidence, version):
    raw = command(["go", "mod", "download", "-json", STI], tmp, quiet=True)
    release = json.loads(raw)
    require(
        release["Path"] + "@" + release["Version"] == STI
        and release["Sum"] == MODULE_SUM
        and release["GoModSum"] == MOD_FILE_SUM,
        "unexpected storetheindex release",
    )
    origin = {k: release[k] for k in ("Path", "Version", "Sum", "GoModSum")}
    origin["upstream"] = "https://github.com/ipni/storetheindex/releases/tag/v0.14.1"
    print(json.dumps(origin))
    tools = {}
    for name, folder in (("storetheindex", Path(release["Dir"])), ("publisher", HERE)):
        binary = tmp / (name + SUFFIX)
        command(
            ["go", "build", *FLAGS, "-o", binary, "."],
            folder,
            label=f"[{name}] go build {' '.join(FLAGS)} -o <build>/{binary.name} .",
        )
        info = command(
            ["go", "version", "-m", binary], label=f"go version -m {binary.name}", quiet=True
        )
        (evidence / (name + ".modules.txt")).write_text(
            info.replace(str(tmp), "<build>"), encoding="utf-8"
        )
        tools[name] = sha(binary)
    tag = command(
        [tmp / ("storetheindex" + SUFFIX), "--version"], label="storetheindex --version"
    ).strip()
    require("v0.14.1" in tag, "version mismatch")
    save(
        evidence / "versions.json",
        {
            "python": platform.python_version(),
            "go": version,
            "os": platform.system(),
            "machine": platform.machine(),
            "storetheindex": origin,
            "version_banner": tag,
            "executables_sha256": tools,
            "go_libipni": "v0.10.0",
            "go_indexer_core": "v0.11.0",
            "go_car_v2": "v2.17.0",
            "CGO_ENABLED": 0,
        },
    )
    save(evidence / "source-sha256.json", source_hashes(HERE))


def reproduce(folder, tmp, offline):
    start = time.monotonic()
    summary = {
        "started": utc(),
        "status": "HOLD",
        "command": "python -B pilot/run.py" + (" --offline" if offline else ""),
        "runs": {},
    }
    save(folder / "summary.json", summary)
    print(summary["command"], summary["started"])
    version = toolchain(tmp, offline)
    build(tmp, folder, version)
    os.environ["GOPROXY"] = "off"
    pub, sti = (tmp / (n + SUFFIX) for n in ("publisher", "storetheindex"))
    for name in ("run-1", "run-2"):
        print("Starting", name, utc())
        run(folder / name, pub, sti)
        summary["runs"][name] = load(folder / name / "run.json")
        save(folder / "summary.json", summary)
    verify_clean_runs(folder, pub)
    command(
        [PYTHON, "-B", "test_pilot.py"],
        label="Run regression tests",
        env={**os.environ, "PILOT_SAMPLE": str(folder / "run-1")},
    )
    summary.update(
        finished=utc(),
        duration_seconds=round(time.monotonic() - start, 3),
        status="PASS",
        injected=[
            "partial advertisement",
            "delayed ingestion",
            "incorrect bytes",
            "withheld removal",
            "intentional reannouncement",
        ],
    )
    save(folder / "summary.json", summary)
    print(json.dumps(summary, indent=2))


def verify(folder, offline):
    verify_checksums(folder)
    require(load(folder / "summary.json")["status"] == "PASS", "run did not pass")
    require(
        source_hashes(HERE) == load(folder / "source-sha256.json"),
        "the source files differ from those that produced this run",
    )
    with tempfile.TemporaryDirectory(prefix="ipni-verify-") as tmp:
        toolchain(Path(tmp), offline)
        verify_clean_runs(folder, build_verifier(Path(tmp)))
    print("Verified source hashes, checksums and both handovers.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="use only cached Go modules")
    destinations = parser.add_mutually_exclusive_group()
    destinations.add_argument("--verify", type=Path, help="audit a completed evidence directory")
    destinations.add_argument("--out", type=Path, help="save evidence to a new directory")
    parser.add_argument("--pilot-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify:
        verify(args.verify.resolve(), args.offline)
        return
    stamp = utc().replace(":", "").replace(".", "-")
    folder = args.out.resolve() if args.out else HERE.parent / "runs" / stamp
    folder.mkdir(parents=True, exist_ok=False)
    print("Saving evidence to", folder)
    try:
        with (
            (folder / "output.log").open("w", encoding="utf-8") as stream,
            contextlib.redirect_stdout(Tee(sys.stdout, stream)),
        ):
            try:
                with tempfile.TemporaryDirectory(prefix="ipni-build-") as tmp:
                    reproduce(folder, Path(tmp), args.offline)
            except Exception as exc:
                status = folder / "summary.json"
                report = load(status) if status.exists() else {}
                report.update(
                    status="HOLD",
                    operational_failure=f"{type(exc).__name__}: {exc}",
                    finished=utc(),
                )
                save(status, report)
                print("HOLD", report["operational_failure"])
                raise SystemExit(1) from exc
    finally:
        (folder / "SHA256SUMS").write_text(inventory(folder), encoding="utf-8")
        verify_checksums(folder)
    print("Evidence checksums verified.")


if __name__ == "__main__":
    main()
