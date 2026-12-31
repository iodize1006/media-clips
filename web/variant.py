"""Telling two copies of the app apart: APP_VARIANT.

Someone running a second copy (a development build, a demo) beside the main
one gets two identical apps on a phone. APP_VARIANT=dev or demo in the env
file gives that copy its own name and icon. Set per copy, not on /admin: the
settings database is what gets copied from one to the other.

The icons are in static/variants/<name>/ under the names the page already
uses, so the addresses don't change; one that isn't there is the normal icon.
"""
import html
import json
import os

from web import common as CM

APP = "Media Clips"
# label: under the icon on a home screen, where a phone cuts a long name.
# heading: in the page. A demo's stays the app's own name, so recordings and
# screenshots of it look like the app itself.
VARIANTS = {
    "dev": {"name": "Media Clips Dev", "label": "Clips Dev", "heading": "Media Clips Dev"},
    "demo": {"name": "Media Clips Demo", "label": "Clips Demo", "heading": APP},
}


def read(value):
    """The variant's key, or "" for the normal app (nothing set, or not one of them)."""
    v = (value or "").strip().lower()
    if v and v not in VARIANTS:
        CM.log.warning("APP_VARIANT is %r, not one of: %s. Using the normal name and icon.", value, ", ".join(VARIANTS))
        return ""
    return v


KEY = read(os.environ.get("APP_VARIANT"))


def icon_path(name):
    """This variant's file for a served icon name, relative to static/, or None for the normal one."""
    if not KEY or "/" in name or not name.startswith(("icon-", "apple-touch-icon")):
        return None
    rel = f"variants/{KEY}/{name}"
    return rel if os.path.isfile(os.path.join(CM.STATIC_DIR, rel)) else None


def page(text):
    """index.html with the variant's title and heading."""
    if not KEY:
        return text
    v = VARIANTS[KEY]
    text = text.replace(f"<title>{APP}</title>", f"<title>{html.escape(v['name'])}</title>", 1)
    return text.replace(f'<meta name="mc-heading" content="{APP}">', f'<meta name="mc-heading" content="{html.escape(v["heading"])}">', 1)


def manifest():
    """manifest.json with the variant's names, or None for the file as it is."""
    if not KEY:
        return None
    with open(os.path.join(CM.STATIC_DIR, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    m["name"], m["short_name"] = VARIANTS[KEY]["name"], VARIANTS[KEY]["label"]
    return m
