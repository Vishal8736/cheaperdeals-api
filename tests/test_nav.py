"""v24.9: whole-project UI pass - the 37-link menu was flattened under 3 mislabeled groups (the old "Catalog" header
sat over P&L, Earnings, Connect, Email, Website and Support too, none of which are catalog/import), several side
pages printed a raw internal status word straight into a chip (untranslated in both languages), and a non-admin
could click a menu link that only led to "access denied". This file checks the fixes for all three."""
from __future__ import annotations

import re

from app.i18n import HI, translate_html
from app.services import mode as MODE
from tests.test_web import client, web_cfg, login  # noqa: F401

_NAV_BLOCK = re.compile(r"<aside\b.*?</aside>|<nav\b.*?</nav>", re.S)
_BOTTOMNAV_STRIP = re.compile(r'<nav class="bottomnav".*?</nav>', re.S)


def _nav_html(html: str) -> str:
    """Just the sidebar + mobile nav markup, so a check for a link or a group header can't be fooled by an
    unrelated occurrence of the same text elsewhere in a page's own content (e.g. the dashboard's own
    "go live -> /settings" shortcut link, which lives in the page body, not the menu)."""
    return "".join(_NAV_BLOCK.findall(html))


def _turn_on_every_business(client) -> None:
    db = client.app.state.database.SessionLocal()
    for key in ("pod", "dropship", "ebook"):
        MODE.set_on(db, key, True)
    db.commit()
    db.close()


def test_nav_is_grouped_into_clear_sections(client):
    login(client)
    nav = _nav_html(client.get("/").text)
    for header in ("Get Started", "Orders and Money", "Store (sabhi frameworks)", "Print-on-demand framework", "Dropship framework", "Affiliate framework", "Marketing and Growth", "AI and Automation"):
        assert header in nav
    # the old group headers no longer sit (wrongly) over this long, unrelated mix of pages
    assert ">Catalog<" not in nav and ">Operate<" not in nav


def test_every_nav_link_still_present_after_regrouping(client):
    login(client)
    _turn_on_every_business(client)  # pod/ebook/browser/dropship-only pages are hidden until their business is on
    nav = _nav_html(client.get("/").text)
    for href in ("/", "/setup", "/keys", "/platforms", "/connect", "/guide", "/workflow", "/orders", "/approvals", "/risk",
                 "/returns", "/pnl", "/analytics", "/products", "/catalog", "/business", "/pod",
                 "/ebook", "/browser", "/traffic", "/video", "/ads", "/programs", "/earnings", "/website",
                 "/support", "/assistant", "/playbook", "/strategy", "/agents", "/coder", "/alerts", "/email",
                 "/system", "/diagnostics", "/users", "/settings"):
        assert f'href="{href}"' in nav, f"nav link to {href} went missing in the regroup"


def test_admin_still_sees_every_nav_link(client):
    login(client)
    _turn_on_every_business(client)
    nav = _nav_html(client.get("/").text)
    for href in ("/settings", "/connect", "/programs", "/system", "/users", "/email", "/keys", "/platforms",
                 "/diagnostics", "/coder"):
        assert f'href="{href}"' in nav


def test_mobile_bottomnav_is_curated_not_an_endless_strip(client):
    """The old mobile bottom nav looped over the full (up to 37-item) nav array with .bottomnav{overflow-x:auto} -
    every icon, no grouping, all in one horizontally-scrolling strip. Now the always-visible strip is just 4 core
    shortcuts + a "More" button, and the full grouped list moved into a "More" sheet (pure CSS, no JS, no new
    route) instead of vanishing off the edge of the screen."""
    login(client)
    html = client.get("/").text
    strip = _BOTTOMNAV_STRIP.search(html).group(0)
    for href in ('href="/"', 'href="/orders"', 'href="/products"', 'href="/alerts"'):
        assert href in strip, f"core shortcut {href} missing from the mobile strip"
    for href in ('href="/settings"', 'href="/connect"', 'href="/pnl"', 'href="/catalog"', 'href="/coder"'):
        assert href not in strip, f"{href} should have moved into the More sheet, not stayed in the strip"
    assert "More" in strip
    # moved, not dropped: the full list (including admin-only pages, since this user is admin) is still reachable
    assert 'id="morenav-toggle"' in html and 'class="morenav-overlay"' in html
    for href in ("/settings", "/connect", "/pnl", "/catalog", "/coder"):
        assert f'href="{href}"' in html


def test_status_word_filter_covers_all_known_statuses_and_falls_back_sensibly(client):
    st = client.app.state.templates.env.filters["st"]
    assert st("done") == "Done"
    assert st("needs_human") == "Needs a human"
    assert st("paid") == "Paid"
    assert st("declined") == "Declined"
    assert st("listed") == "Listed"
    assert st("some_future_status") == "Some future status"  # unknown -> readable guess, never the raw enum


def test_new_status_words_and_nav_headers_are_in_the_hinglish_dictionary():
    for phrase in ("Get Started", "Orders and Money", "Store (sabhi frameworks)", "Print-on-demand framework", "Dropship framework", "Affiliate framework", "Marketing and Growth", "AI and Automation",
                   "Error", "Draft", "Published", "Refunded", "Sent", "Closed", "Answered", "Created", "Listed",
                   "Queued", "Running", "Needs a human", "Approved", "Declined", "Paid", "Hidden", "Waiting for reply",
                   "Good opportunity", "Check price", "Check rate", "Price too old", "Not profitable", "No data",
                   "No price entered"):
        assert phrase in HI, f"{phrase!r} has no Hinglish translation yet"
    # and the translation layer actually swaps it when rendered inside a page
    assert translate_html("<span>Needs a human</span>") == "<span>Insaan chahiye</span>"
    assert translate_html("<h2>Orders and Money</h2>") == "<h2>Orders aur Paisa</h2>"


def test_mobile_app_page_and_menu_entry(client):
    login(client)
    r = client.get("/mobileapp")
    assert r.status_code == 200 and "App install karo" in r.text
    assert 'href="/mobileapp"' in _nav_html(client.get("/").text)
    assert 'rel="manifest"' in client.get("/").text and "/sw.js" in client.get("/").text
