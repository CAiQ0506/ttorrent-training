"""Fetch the pinned upstream snapshot and build the basic client."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import urlretrieve
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
UPSTREAM = "https://codeload.github.com/myliang/yet-another-bt/zip/2700155"


def prepare(archive, name, vendor, jobs):
    patch = ROOT / "patches" / f"{name}.patch"
    checksum = sha256(patch.read_bytes()).hexdigest()
    source = vendor / name
    stamp = source / ".training-patch"
    if source.is_dir():
        if not stamp.is_file() or stamp.read_text().strip() != checksum:
            raise SystemExit(f"{source} contains a different source snapshot; use a fresh --vendor directory.")
    else:
        with TemporaryDirectory(dir=vendor) as directory:
            with ZipFile(archive) as original:
                original.extractall(directory)
            staged, = Path(directory).iterdir()
            subprocess.run(["git", "init", "-q"], cwd=staged, check=True)
            subprocess.run(["git", "apply", "--check", str(patch)], cwd=staged, check=True)
            subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=staged, check=True)
            (staged / ".training-patch").write_text(checksum + "\n")
            staged.rename(source)
    subprocess.run(["make", f"-j{jobs}"], cwd=source, check=True)
    subprocess.run(["make", "test"], cwd=source, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Previously downloaded upstream ZIP")
    parser.add_argument("--vendor", type=Path, default=ROOT / "vendor")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--strategy", action="store_true", help="Also build the separate optimization experiment")
    args = parser.parse_args()
    vendor = args.vendor.resolve()
    vendor.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as scratch:
        archive = args.archive
        if archive is None:
            archive = Path(scratch) / "upstream.zip"
            urlretrieve(UPSTREAM, archive)
        for name in ("basic", "strategy") if args.strategy else ("basic",):
            prepare(archive, name, vendor, args.jobs)


if __name__ == "__main__":
    main()
