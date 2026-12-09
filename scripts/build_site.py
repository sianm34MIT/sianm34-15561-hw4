"""Assemble the static site into _site/, optionally serve it.

Copies site/ files and figures/*.png into _site/.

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
    """Rebuild _site/ from site/ and figures/*.png.

    Empties _site/ in place (best effort: locked files or folders are
    skipped silently), copies site/ into it, copies figures/*.png into
    _site/figures/, and adds an empty .nojekyll file. Prints a warning
    to stderr for every <img> src in _site/index.html that does not
    exist under _site/.

    Args:
        None.

    Returns:
        Path: The output folder, REPO/_site.
    """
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
    """Extract the src values of <img> tags from an HTML file.

    Args:
        html (Path): HTML file to scan, read as UTF-8.

    Returns:
        list[str]: The src attribute values in document order. Only
        double-quoted src attributes are matched.
    """
    import re
    return re.findall(r'<img[^>]+src="([^"]+)"', html.read_text(encoding="utf-8"))


def main() -> int:
    """Build _site/ and, if --serve PORT is given, serve it locally.

    Parses --serve from sys.argv. When serving, blocks forever on
    http://127.0.0.1:PORT with a threaded static file server.

    Args:
        None.

    Returns:
        int: Exit status 0 (not reached while serving).
    """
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
