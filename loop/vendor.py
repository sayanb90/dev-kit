"""Copy the loop core into a repo: `python loop/vendor.py <repo root>`.

Writes <repo>/.devkit/loop/ with the devkit_loop package, base.toml, the prompts and VERSION.json (dev-kit commit, version, a sha256
per file).  The repo commits the copy; its own test runs `python -m devkit_loop.vendorcheck` so an edit to the copy fails CI.  Updating
the loop in a repo is re-running this script in a PR, and `.devkit/**` is red zone, so it needs the owner.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from devkit_loop import VERSION  # noqa: E402
from devkit_loop.vendorcheck import sha256  # noqa: E402

COPY = ["base.toml", "devkit_loop/*.py", "prompts/*.md"]


def dev_kit_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def vendor(repo: Path) -> Path:
    dest = Path(repo) / ".devkit" / "loop"
    if dest.exists():
        shutil.rmtree(dest)
    files: dict[str, str] = {}
    for pattern in COPY:
        for src in sorted(HERE.glob(pattern)):
            rel = src.relative_to(HERE).as_posix()
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
            files[rel] = sha256(out)
    meta = {"version": VERSION, "devkit_commit": dev_kit_commit(), "files": files}
    (dest / "VERSION.json").write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    return dest


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python loop/vendor.py <repo root>", file=sys.stderr)
        raise SystemExit(2)
    print(f"vendored loop {VERSION} into {vendor(Path(sys.argv[1]))}")
