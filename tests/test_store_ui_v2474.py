"""v24.74 storefront: new UI features are present, the script parses, and the copies in the site folders match the served one."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "api" / "app" / "storefront" / "app.js"


def test_storefront_features_present():
    js = SRC.read_text(encoding="utf-8")
    for needle in ("data-wish", "data-share", "data-zoom", "data-more", "data-clear", "data-pmin", "data-stock", "id=\"mq\"", "Recently viewed", "You may also like",
                   "#p=", "free shipping", "autocomplete=", "storage", "totop"):
        assert needle in js, needle


def test_storefront_script_parses():
    node = shutil.which("node")
    if not node:
        return
    assert subprocess.run([node, "--check", str(SRC)], capture_output=True).returncode == 0


def test_site_folder_copies_match():
    for d in ("storefront-sites/shop", "storefront-sites/content", "storefront-only"):
        p = ROOT / d / "app.js"
        if p.exists():
            assert p.read_text(encoding="utf-8") == SRC.read_text(encoding="utf-8"), d
