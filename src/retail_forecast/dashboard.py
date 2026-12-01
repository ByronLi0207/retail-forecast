"""Write an offline dashboard for the latest forecast and rolling evaluation."""

import json
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path
from string import Template


def write_dashboard(path: Path, payload: Mapping[str, object]) -> Path:
    """Export a self-contained HTML report suitable for static hosting."""
    assets = files("retail_forecast").joinpath("assets")
    template = Template(assets.joinpath("dashboard.html").read_text(encoding="utf-8"))
    encoded = json.dumps(dict(payload), allow_nan=False, separators=(",", ":"))
    # Keep user-facing descriptions as data even when they contain HTML.
    encoded = encoded.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    document = template.substitute(
        styles=assets.joinpath("dashboard.css").read_text(encoding="utf-8"),
        behavior=assets.joinpath("dashboard.js").read_text(encoding="utf-8"),
        payload=encoded,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")
    return path
