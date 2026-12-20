"""Export the dashboard as a static site (used for the GitHub Pages live demo).

The exported site is the same dashboard in "static" mode: it loads the three
output files from ``data/`` and filters them in the browser, so it can be
hosted on any static file host without running Python. Reprocessing is only
available in the server version.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

from ..config import Settings
from ..pipeline import PipelineResult, run_pipeline
from .app import STATIC_DIR

SERVER_MODE_META = '<meta name="sic-mode" content="server">'
STATIC_MODE_META = '<meta name="sic-mode" content="static">'


def export_static_site(settings: Settings, out_dir: str | Path) -> tuple[Path, PipelineResult]:
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    (out / "static").mkdir(parents=True)

    # Process the inbox straight into the site's data folder.
    result = run_pipeline(replace(settings, output_dir=out / "data"), write=True)

    for asset in ("app.js", "styles.css"):
        shutil.copy2(STATIC_DIR / asset, out / "static" / asset)

    index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    if SERVER_MODE_META not in index:
        raise RuntimeError(
            "index.html is missing the sic-mode meta tag; cannot build a static site"
        )
    (out / "index.html").write_text(
        index.replace(SERVER_MODE_META, STATIC_MODE_META), encoding="utf-8"
    )
    # Serve files as-is on GitHub Pages (no Jekyll processing).
    (out / ".nojekyll").write_text("", encoding="utf-8")
    return out, result
