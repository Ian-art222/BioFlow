"""Read only the self-contained JSON in non-graph reports."""

import json
import re


def extract(html):
    assert html.startswith("<!doctype html>")
    assert "<script src=" not in html and "https://" not in html
    match = re.search(r'<script id="snapshot" type="application/json">(.*?)</script>', html, re.S)
    assert match
    return json.loads(match[1])
