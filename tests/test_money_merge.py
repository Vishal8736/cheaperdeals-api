"""v24.12: /finance and /pnl merged into one Money page (services/pnl.py + routers/pnl.py + templates/pnl.html).
Covers: the Shop (dropship+pod) row no longer double-counts shipping/refunds for a mixed-kind order (the bug that
existed because the old code called the per-sub-business sells() twice with independent 'seen' sets), the
per-business profit now includes refunds/payment fees for Shop, the merged page's 3 tabs, and backward-compatible
expense tagging ('pod'/'dropship' from before this merge still roll up into the Shop row)."""
from __future__ import annotations

from decimal import Decimal

from app.models import Connection, Expense, Order, OrderItem, Product, ReturnCase
from app.services import finance as FIN
from app.services import pnl as P
from tests.test_agents_catalog import client, web_cfg  # noqa: F401
from tests.test_web import login, post


def _mixed_order(db, ship="4.00"):
    """One order with a plain-dropship item and a POD-sourced item - the kind of order that only became possible
    once Shop (dropship+pod) started sharing one cart/checkout in v24.11."""
    conn = Connection(kind="supplier", type="pod_printful", name="Printful")
    db.add(conn)
    db.flush()
    p_drop = Product(store_product_id="D1", sku="D1", title="Mug", supplier_price=Decimal("3.00"), selling_price=Decimal("15.00"), stock=10)
    p_pod = Product(store_product_id="P1", sku="P1", title="Poster", supplier_price=Decimal("4.00"), selling_price=Decimal("20.00"), stock=10, supplier_connection_id=conn.id)
    db.add_all([p_drop, p_pod])
    db.flush()
    o = Order(store_order_id="MIX-1", store_order_number="MIX-1", status="delivered", total=Decimal("35.00"), currency="USD", ship_cost_usd=Decimal(ship))
    db.add(o)
    db.flush()
    db.add_all([
        OrderItem(order_id=o.id, product_id=p_drop.id, sku="D1", title="Mug", quantity=1, unit_price=Decimal("15.00"), unit_cost=Decimal("3.00")),
        OrderItem(order_id=o.id, product_id=p_pod.id, sku="P1", title="Poster", quantity=1, unit_price=Decimal("20.00"), unit_cost=Decimal("4.00")),
    ])
    db.commit()
    return o


def test_shop_row_does_not_double_count_shipping_for_a_mixed_dropship_pod_order(db):
    _mixed_order(db, ship="4.00")
    s = P.summary(db, None)
    rows = {r["key"]: r for r in s["rows"]}
    assert set(rows) == {"shop", "affiliate", "ebook"}  # one combined Shop row, not separate pod/dropship rows
    shop = rows["shop"]
    assert shop["revenue"] == Decimal("35.00")
    # cogs = supplier cost (3+4) + shipping, shipping counted ONCE even though the order mixes a dropship item
    # and a POD item - the old code (two independent sells("pod",...)/sells("dropship",...) calls, each with its
    # own 'seen' set) would have added the $4 shipping twice here.
    assert shop["cogs"] == Decimal("11.00")


def test_shop_profit_subtracts_refund_and_fee_and_adds_back_supplier_refund(db, rt):
    o = _mixed_order(db, ship="4.00")
    FIN.save_business(db, {"payment_fee_pct": "10"})
    db.commit()
    r = FIN.open_return(db, o, "damaged")
    FIN.move_return(db, rt, r, "approved")
    FIN.move_return(db, rt, r, "received")
    FIN.move_return(db, rt, r, "refunded", refund="20", supplier_refund="5")
    db.commit()
    s = P.summary(db, None)
    shop = [r for r in s["rows"] if r["key"] == "shop"][0]
    assert shop["refund"] == Decimal("20.00") and shop["supplier_refund"] == Decimal("5.00")
    assert shop["fee"] == Decimal("3.50")  # 10% of 35.00 revenue
    # profit = revenue - cogs - fee - refund + supplier_refund - expenses = 35 - 11 - 3.50 - 20 + 5 - 0
    assert shop["profit"] == Decimal("5.50")


def test_affiliate_and_ebook_rows_have_zeroed_refund_fee_for_uniform_shape(db):
    s = P.summary(db, None)
    for key in ("affiliate", "ebook"):
        row = [r for r in s["rows"] if r["key"] == key][0]
        assert row["refund"] == Decimal("0") and row["fee"] == Decimal("0") and row["supplier_refund"] == Decimal("0")


def test_expense_tagged_pod_or_dropship_before_the_merge_still_rolls_into_shop(db):
    db.add_all([Expense(biz="pod", category="ads", amount_usd=Decimal("2.00")), Expense(biz="dropship", category="tools", amount_usd=Decimal("1.00")),
                Expense(biz="shop", category="hosting", amount_usd=Decimal("0.50"))])
    db.commit()
    s = P.summary(db, None)
    shop = [r for r in s["rows"] if r["key"] == "shop"][0]
    assert shop["expenses"] == Decimal("3.50")


def test_order_ledger_matches_the_old_finance_page_math(db, rt):
    o = _mixed_order(db, ship="4.00")
    r = FIN.open_return(db, o, "damaged")
    FIN.move_return(db, rt, r, "approved")
    FIN.move_return(db, rt, r, "received")
    FIN.move_return(db, rt, r, "refunded", refund="10", supplier_refund="2")
    db.commit()
    ledger = P.order_ledger(db)
    assert ledger["total"]["revenue"] == Decimal("35.00") and ledger["total"]["refund"] == Decimal("10.00")
    assert len(ledger["rows"]) == 1 and ledger["rows"][0]["order"].id == o.id


# ---- page / router --------------------------------------------------------------------------
def test_money_page_has_three_tabs_and_finance_route_is_gone(client):
    tok = login(client)
    assert client.get("/finance").status_code == 404
    biz = client.get("/pnl").text
    assert "Business-wise P&amp;L" in biz or "Business-wise P&L" in biz
    orders = client.get("/pnl?tab=orders").text
    assert "Shop order ledger" in orders or "Mahine ke hisaab" in orders
    settings = client.get("/pnl?tab=settings").text
    assert 'name="business_name"' in settings
    assert client.get("/pnl.csv").status_code == 200
    assert client.get("/pnl/orders.csv").status_code == 200
    r = post(client, "/pnl/business", tok, business_name="Vishal Traders", payment_fee_pct="4")
    assert r.status_code == 303
    assert "Vishal Traders" in client.get("/pnl?tab=settings").text


def test_money_expense_form_accepts_shop_rejects_legacy_and_unknown_biz_tags(client):
    """The dropdown only offers "", "shop", "affiliate", "ebook" now - "pod"/"dropship" (valid before this merge)
    are no longer offered and the form refuses them, same as any other unknown value. Old rows already tagged
    "pod"/"dropship" still count towards the Shop row (see test_expense_tagged_pod_or_dropship_before_the_merge_
    still_rolls_into_shop above) - this is just about what the live form accepts going forward."""
    tok = login(client)
    assert post(client, "/pnl/expense", tok, biz="shop", category="hosting", amount="1.00").status_code == 303
    post(client, "/pnl/expense", tok, biz="pod", category="ads", amount="1.00")
    post(client, "/pnl/expense", tok, biz="nope", category="ads", amount="1.00")
    with client.app.state.database.SessionLocal() as db:
        assert db.query(Expense).count() == 1  # only the "shop" one went through


def test_wizard_business_step_points_at_money_settings(db, cfg):
    from app.services import wizard
    steps = {s["key"]: s for s in wizard.steps(db, cfg)}
    assert steps["business"]["href"] == "/pnl?tab=settings"


def test_wizard_shows_every_framework_in_one_place_both_modes(db, cfg):
    """v24.22: Printful/Printify (pod), Gumroad (ebook), VPS hosting (v24.21) and the business switchboard must all
    show up in the single Setup wizard index - in whichever business mode the account is in. Pure-affiliate mode
    rebuilds the step list from an allowlist (_affiliate_steps' `keep`/`order`); a new step key left out of that
    allowlist would silently vanish there even though it's present in the main (dropship/pod) list - this guards
    against exactly that regression."""
    from app.services import mode as MODE
    from app.services import wizard
    new_keys = {"switchboard", "pod", "ebook", "vps", "telegram", "email"}

    steps = {s["key"]: s for s in wizard.steps(db, cfg)}  # conftest defaults to dropship+pod+affiliate all on
    assert new_keys <= steps.keys()
    assert steps["pod"]["href"] == "/connect" and steps["ebook"]["href"] == "/ebook" and steps["vps"]["href"] == "/vpshost"

    MODE.set_on(db, "dropship", False)
    MODE.set_on(db, "pod", False)
    db.commit()
    assert MODE.is_affiliate(db) is True
    aff_steps = {s["key"]: s for s in wizard.steps(db, cfg)}
    assert new_keys <= aff_steps.keys()  # must not disappear in the default (affiliate-only) mode
