"""Assemble the static site into _site/ (site/ files + figures/*.png), optionally serve it.

Usage:
    python scripts/build_site.py            # build _site/
    python scripts/build_site.py --serve 8000
"""

from __future__ import annotations

import argparse
import functools
import http.server
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "_site"


def build() -> Path:
    # Overwrite in place rather than deleting _site/: on Windows, OneDrive or a running server can
    # lock the folder, and rmtree then fails. Stale files are removed one by one where possible.
    OUT.mkdir(exist_ok=True)
    for old in sorted(OUT.rglob("*"), reverse=True):
        try:
            old.unlink() if old.is_file() else old.rmdir()
        except OSError:
            pass
    shutil.copytree(REPO / "site", OUT, dirs_exist_ok=True)
    (OUT / "figures").mkdir(exist_ok=True)
    for png in (REPO / "figures").glob("*.png"):
        shutil.copy2(png, OUT / "figures" / png.name)
    (OUT / ".nojekyll").touch()
    missing = [ref for ref in _image_refs(OUT / "index.html") if not (OUT / ref).exists()]
    if missing:
        print(f"WARNING: page references missing images: {missing}", file=sys.stderr)
    return OUT


def _image_refs(html: Path) -> list[str]:
    import re
    return re.findall(r'<img[^>]+src="([^"]+)"', html.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", type=int, metavar="PORT")
    args = ap.parse_args()
    out = build()
    print(f"built {out}")
    if args.serve:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
        print(f"serving on http://localhost:{args.serve}")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.serve), handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
