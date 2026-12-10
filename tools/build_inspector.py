"""Inline inspector/data/bundle.json into one self-contained HTML file.

Usage: python tools/build_inspector.py [--bundle inspector/data/bundle.json] [--out docs/index.html]
"""
import argparse
import json
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--bundle", default="inspector/data/bundle.json")
ap.add_argument("--template", default="inspector/index.html")
ap.add_argument("--out", default="docs/index.html")
a = ap.parse_args()
html = Path(a.template).read_text(encoding="utf-8")
data = json.dumps(json.loads(Path(a.bundle).read_text(encoding="utf-8")), ensure_ascii=False, separators=(",", ":"))
data = data.replace("</", "<\\/")
marker = '<script id="bundle" type="application/json">null</script>'
assert marker in html, "bundle placeholder not found"
out = html.replace(marker, '<script id="bundle" type="application/json">' + data + "</script>")
Path(a.out).parent.mkdir(parents=True, exist_ok=True)
Path(a.out).write_text(out, encoding="utf-8")
print("wrote %s (%.1f MB)" % (a.out, len(out.encode("utf-8")) / 1e6))
