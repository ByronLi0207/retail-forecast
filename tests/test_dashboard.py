"""Regression coverage for the standalone buyer dashboard export."""

import json
from html.parser import HTMLParser

from retail_forecast.dashboard import write_dashboard


class DashboardMarkup(HTMLParser):
    """Read the embedded data and count executable script tags."""

    def __init__(self):
        super().__init__()
        self.scripts = []
        self.data = []
        self.in_payload = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.scripts.append(attrs)
        if tag == "template" and attrs.get("id") == "run-data":
            self.in_payload = True

    def handle_endtag(self, tag):
        if tag == "template":
            self.in_payload = False

    def handle_data(self, data):
        if self.in_payload:
            self.data.append(data)


def test_dashboard_embeds_literal_sku_description_without_creating_scripts(tmp_path):
    description = "Gift & card </template></script><script>alert(1)</script>"
    payload = {"skus": [{"sku": "1", "description": description}]}
    target = tmp_path / "site" / "index.html"

    assert write_dashboard(target, payload) == target

    dashboard = DashboardMarkup()
    dashboard.feed(target.read_text(encoding="utf-8"))
    assert len(dashboard.scripts) == 1
    assert all("src" not in script for script in dashboard.scripts)
    assert json.loads("".join(dashboard.data)) == payload
