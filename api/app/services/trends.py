"""Trending-topic signal for POD (v24.5, opt-in: pod_trend_on setting, default OFF).

Honest scope: this pulls YouTube's free, public "trending videos" chart (YouTube Data API v3 - a free API key, no OAuth,
no login) and maps it to one of YOUR OWN already-configured POD niches (the ones on the POD page: coffee, dogs, cats,
fitness, gardening, teachers, travel, books, gaming, positive, or whatever you typed there) by video CATEGORY - never
to a show, movie, game, song or celebrity name. Instagram has no equivalent free/public "what's trending" API (its
Graph API needs a verified business account and does not expose a trending endpoint), so it is intentionally left out
rather than faked with a web scrape.

This never changes WHAT a design says. pod_designer.py's own safeguards (the BLOCKED brand/character/celebrity list,
safe_text(), and the AI prompt that explicitly forbids brand/character/celebrity names) still own that and are
completely unchanged by this file. All this does is nudge WHICH of your own niches pod_agent picks first in a run, on
a day that niche also happens to be genuinely popular on YouTube right now - a generic "cricket is having a moment, so
make a fitness/sports design today instead of coffee" kind of nudge, not "print this specific trending thing"."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from ..db import utcnow
from . import settings_service as S
from . import shopcfg as C

log = logging.getLogger("cheapedeal.trends")
API = "https://www.googleapis.com/youtube/v3/videos"
CHECK_EVERY_HOURS = 6

# YouTube's own category ids -> a plain English name, straight from the API's assignCategory list (never a show/character/brand name)
CATEGORIES = {"1": "film", "2": "autos", "10": "music", "15": "pets", "17": "sports", "19": "travel", "20": "gaming",
              "22": "people", "23": "comedy", "24": "entertainment", "25": "news", "26": "howto", "27": "education", "28": "tech"}
# category -> the closest of pod_designer's OWN built-in niches (a category can only ever point at a niche you already have, never a new word)
CATEGORY_TO_NICHE = {"gaming": "gaming", "sports": "fitness", "pets": "dogs", "travel": "travel", "education": "teachers",
                      "howto": "gardening", "music": "positive", "comedy": "positive", "tech": "gaming"}


def configured(db) -> bool:
    return bool(C.read_secret(db, "youtube_api_key"))


def _fetch_top_category(db) -> str:
    """One call to YouTube's public trending chart; returns the single most common video category right now, or ''
    on any error (no API key, bad key, network down, quota used up) - callers must treat '' as 'no signal today'."""
    key = C.read_secret(db, "youtube_api_key")
    region = S.get(db, "youtube_trend_region", "IN") or "IN"
    try:
        r = C.client().get(API, params={"part": "snippet", "chart": "mostPopular", "regionCode": region, "maxResults": 50, "key": key})
        r.raise_for_status()
        counts: dict[str, int] = {}
        for item in r.json().get("items", []):
            name = CATEGORIES.get(str(item.get("snippet", {}).get("categoryId", "")))
            if name:
                counts[name] = counts.get(name, 0) + 1
        return max(counts, key=counts.get) if counts else ""
    except Exception as e:
        log.warning("youtube trending fetch failed: %s", e)
        return ""


def top_category(db) -> str:
    """The cached top trending category (refreshed at most once every CHECK_EVERY_HOURS, so a POD run never makes a
    live network call on every single design). '' means no signal (no key set, or the last check found/had nothing)."""
    if not configured(db):
        return ""
    checked_at = S.get(db, "trend_checked_at", "")
    if checked_at:
        try:
            if utcnow() - datetime.fromisoformat(checked_at) < timedelta(hours=CHECK_EVERY_HOURS):
                return S.get(db, "trend_top_category", "")
        except ValueError:
            pass
    cat = _fetch_top_category(db)
    S.set_value(db, "trend_top_category", cat)
    S.set_value(db, "trend_checked_at", utcnow().isoformat(timespec="seconds"))
    return cat


def trending_niche(db, your_niches: list[str]) -> str | None:
    """Which of YOUR configured niches (as typed on the POD page) best matches what's trending on YouTube right now -
    or None if trending is off, no API key is set, the call failed, or nothing trending maps to any niche you picked."""
    if not S.get_bool(db, "pod_trend_on"):
        return None
    cat = top_category(db)
    if not cat:
        return None
    niche = CATEGORY_TO_NICHE.get(cat)
    return niche if niche and niche in your_niches else None
