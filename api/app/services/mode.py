"""Which businesses are switched on (v19/v20). The project is a set of separate businesses, each with its own ON/OFF:
affiliate (partner links + network APIs), pod (print-on-demand: designs made here, printed and shipped by Printful/Printify), dropship (a supplier
ships; its browser agent reads supplier pages), ebook (own PDFs sold on their own site). `sells` means a business that takes orders on our own checkout is on (pod or dropship); with neither on, the website has no
cart and every product is a "Buy at <merchant>" link. Older code asks `is_affiliate()` / `current()`: kept, defined from the flags."""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import settings_service as S

DEFAULT = "affiliate"
KEYS = ("affiliate", "pod", "dropship", "ebook")
# jobs that only make sense when we take and fulfil orders ourselves
DROPSHIP_JOBS = {"process_pending", "intake_sweep", "tracking_sync", "stock_price_sync", "reconcile", "strategy_run", "price_watch",
                 "playbook_run", "catalog_run", "shop_watch"}
# the one business a job belongs to (jobs not listed here follow `sells`)
JOB_OWNER = {"affiliate_run": "affiliate", "earnings_run": "affiliate", "pod_run": "pod", "pod_manager_run": "pod", "pod_care_run": "pod", "ebook_run": "ebook", "browser_run": "dropship", "catalog_run": "dropship"}
# nav keys hidden when no selling business is on
DROPSHIP_NAV = {"orders", "approvals", "strategy", "returns", "risk", "playbook", "catalog", "support"}


def is_on(db: Session, key: str) -> bool:
    if key not in KEYS:
        return False
    return S.get(db, f"biz_{key}_on", "true" if key == "affiliate" else "false") == "true"


def set_on(db: Session, key: str, on: bool) -> bool:
    if key not in KEYS:
        return False
    S.set_value(db, f"biz_{key}_on", "true" if on else "false")
    return True


def sells(db: Session) -> bool:
    return is_on(db, "dropship") or is_on(db, "pod")


def current(db: Session) -> str:
    return "dropship" if sells(db) else "affiliate"


def is_affiliate(db: Session) -> bool:
    return not sells(db)


def set_mode(db: Session, mode: str) -> str:
    """Legacy switch (pre-v20): dropship = every selling business on, affiliate = selling businesses off. The UI control for
    this was removed (v24.1: the Business page's per-business switchboard fully replaces it and is more precise - it can
    turn dropship or pod on separately), but the function stays for anything that still wants to flip both at once.
    Debug note (v24.1): this used to also write a "business_mode" Setting row that nothing ever read back - current()/
    is_affiliate() always computed the mode live from biz_dropship_on/biz_pod_on, so that write was dead; removed it."""
    on = mode == "dropship"
    set_on(db, "dropship", on)
    set_on(db, "pod", on)
    return "dropship" if on else "affiliate"


def job_allowed(db: Session, job: str) -> bool:
    owner = JOB_OWNER.get(job)
    if owner:
        return is_on(db, owner)
    if job in DROPSHIP_JOBS:
        return sells(db)
    return True


def nav_hide(db: Session) -> list[str]:
    hide = set() if sells(db) else set(DROPSHIP_NAV)
    if not is_on(db, "pod"):
        hide |= {"pod", "pod_designs", "pod_listings", "pod_settings", "pod_care", "podmanager", "pod_studio", "pod_finder", "fw_pod"}
    if not is_on(db, "affiliate"):
        hide |= {"earnings", "fw_affiliate"}
    if not is_on(db, "ebook"):
        hide |= {"ebook", "fw_ebook"}
    if not is_on(db, "dropship"):
        hide |= {"browser", "fw_dropship"}
    return sorted(hide)
