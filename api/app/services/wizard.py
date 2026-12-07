"""Setup wizard: every step is checked against the real state of the system (nothing is ticked by hand)."""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Connection, Ebook, FxRate, MarketPrice, Product
from . import assistant as AI
from . import ext_sales as ESX
from . import finance as FIN
from . import launch, mailer
from . import mode as MODE
from . import settings_service as S


def steps(db: Session, cfg) -> list[dict]:
    sup = db.query(Connection).filter(Connection.kind == "supplier", Connection.type == "cj_dropshipping", Connection.enabled.is_(True)).all()
    sto = db.query(Connection).filter(Connection.kind == "store", Connection.type != "mock_store", Connection.enabled.is_(True)).all()
    pod_conns = db.query(Connection).filter(Connection.kind == "supplier", Connection.type.in_(("pod_printful", "pod_printify")), Connection.enabled.is_(True)).all()
    sup_ok = any(c.last_status == "ok" for c in sup)
    sto_ok = any(c.last_status == "ok" for c in sto)
    pod_ok = any(c.last_status == "ok" for c in pod_conns)
    both = S.get_bool(db, "host_use_cli")
    site_url = S.get(db, "host_vercel_url", "") or S.get(db, "shop_site_url", "")
    host_ok = both and launch.state(db) == "ok"
    rates = db.query(FxRate).filter(FxRate.source != "seed").count() > 1
    any_biz_on = any(MODE.is_on(db, k) for k in MODE.KEYS)
    S_ = [
        dict(key="switchboard", title="Kaunse business chalu hain (switchboard)", required=False, done=any_biz_on, href="/business", link="Business",
             what="Affiliate / Print-on-demand / Dropship / Ebook - ek ya kayi ek saath ON kar sakte ho.",
             where="Business page par har business ka apna ON/OFF hai. Yahi se tay hota hai neeche kaunse steps zaroori hain."),
        dict(key="login", title="Login aur password", required=True, done=True, href="/users", link="Users aur 2FA",
             what="Tumhara admin username/password pehle se bana hua hai (jo start karte time terminal mein dikha tha).",
             where="Password badalna ho to Settings ya terminal mein: python scripts/local_run.py --reset-password. Internet par chalate ho to 2FA zaroor lagao (Users page)."),
        dict(key="business", title="Business ki details", required=False, done=bool(FIN.business(db)["business_name"]), href="/pnl?tab=settings", link="Money > Settings > Business details",
             what="Business ka naam, address, (GSTIN), invoice prefix, payment gateway fee %.",
             where="Ye invoice par chhapta hai aur Money ke profit mein payment fee ginti hai. Fee % apne payment provider (Stripe/PayPal/Razorpay) ke pricing page par milta hai."),
        dict(key="supplier", title="Supplier jodo (CJ Dropshipping)", required=True, done=sup_ok, href="/keys", link="API Keys",
             what="Tumhari CJ Dropshipping API key (ek key, koi Authorize nahi).",
             where="API Keys page par CJ wala box: key paste karke save karo. Ek baar set karne par hamesha ke liye save rehti hai aur neeche CJ ke options (shipping, markup, margin) khul jate hain."
                   + (" Abhi tumhara supplier jura hai par test pass nahi hua: Connect page par error dekho." if sup and not sup_ok else "")),
        dict(key="hosting", title="Dukaan online karo (Vercel + Render)", required=True, done=host_ok, href="/keys", link="API Keys (CLI login)",
             what="Vercel, Render, GitHub aur Neon (free database) mein browser se ek baar login. Koi API key ya password bharna nahi.",
             where="API Keys page par chaaron 'login (CLI)' dabao, browser mein allow karo. Phir upar Start dabao: project check karta hai ki Render/Vercel par dukaan pehle se hai ya nahi; nahi hai to bana deta hai."
                   + (" Abhi: login shuru hua par launch poora nahi hua (Website jodo page par log dekho)." if both and not host_ok else "")
                   + (f" Dukaan: {site_url}" if site_url else "")),
        dict(key="store", title="Dusra store (optional: Shopify/Woo)", required=False, done=sto_ok, href="/connect", link="Connect",
             what="Apni dukaan (upar wala step) ke alawa Shopify ya WooCommerce par bhi bechna ho to.",
             where="Zaroori nahi. AIO Autonomous Business Framework ki apni dukaan alag se kaam karti hai."
                   + (" Store jura hai par test pass nahi hua." if sto and not sto_ok else "")),
        dict(key="pod", title="Print-on-demand jodo (Printful/Printify)", required=MODE.is_on(db, "pod"), done=pod_ok, href="/connect", link="Connect",
             what="Printful ya Printify ka API token, taaki designs print+ship ho sakein.",
             where="Connect page par Printful/Printify chuno, token paste karo. Ek se zyada store/shop hon to Store/Shop ID bhi daalna padega (token test karte waqt agar sirf ek hi hai to khud mil jata hai)."
                   + (" Jura hai par test pass nahi hua: Connect page par error dekho." if pod_conns and not pod_ok else "")
                   + ("" if MODE.is_on(db, "pod") else " (Abhi POD business OFF hai - Business page se ON karo tab ye zaroori banega.)")),
        dict(key="ebook", title="Ebook bechna (Gumroad, optional)", required=MODE.is_on(db, "ebook"), done=ESX.has_token(db), href="/ebook", link="Ebook",
             what="Gumroad access token, taaki tumhari ebooks wahan se bhi bik sakein aur sales yahan dikhe.",
             where="Gumroad > Settings > Advanced > Applications se access token banao, Ebook page par daalo."
                   + ("" if MODE.is_on(db, "ebook") else " (Abhi Ebook business OFF hai - Business page se ON karo tab ye zaroori banega.)")),
        dict(key="shipping", title="Shipping method", required=True, done=bool(S.get(db, "default_logistic_name", "")), href="/settings", link="Settings",
             what="Supplier ko batana ki maal kaise bhejna hai (jaise CJPacket Ordinary).", where="Sabse aasaan: Settings mein AUTO likho, to har order ke liye CJ ka sabse sasta method khud chuna jata hai. Bina iske live nahi ja sakte."),
        dict(key="products", title="Products", required=True, done=db.query(Product).count() > 0, href="/catalog", link="Import products",
             what="Kam se kam ek product jo tum bechna chahte ho.", where="Import products page par supplier ke catalog se chuno. Pehle CJ jodo, phir uska catalog yahan dikhega."),
        dict(key="fx", title="Exchange rates confirm", required=False, done=rates, href="/strategy", link="Strategy > Rates",
             what="INR, EUR, GBP... ke rates. Bina confirm kiye Strategy autopilot paisa-sambandhit faisle nahi leta.", where="Strategy page par rates ke saamne 'Confirm' dabao (rate Google/XE par dekh kar)."),
        dict(key="market", title="Dusre desh ka price (arbitrage)", required=False, done=db.query(MarketPrice).count() > 0, href="/strategy", link="Strategy",
             what="Jis desh mein product mehenga bikta hai wahan ka price, ya eBay Price watch ki keys.", where="Strategy page par haath se daalo, ya Price watch panel mein free eBay developer keys (developer.ebay.com) daalo."),
        dict(key="telegram", title="Telegram alerts (optional)", required=False, done=bool(cfg.telegram_bot_token and cfg.telegram_chat_id), href="/system", link="System",
             what="Telegram bot token + chat id, taaki har zaroori alert phone par turant mile.", where="@BotFather se bot banao, token lo; chat id @userinfobot se milta hai. System page par dono daalo."),
        dict(key="email", title="Email bhejna (optional)", required=False, done=mailer.configured(db), href="/email", link="Email",
             what="SMTP settings, taaki customer/seller ko email (invoice, order update) khud-ba-khud chala jaaye.", where="Email page par SMTP host/port/username/password daalo. Gmail use kar rahe ho to App Password banao (normal password kaam nahi karta)."),
        dict(key="ai", title="AI Assistant (optional)", required=False, done=AI.configured(db), href="/assistant", link="AI Assistant",
             what="Base URL + API key + model naam, taaki AI tumhare har sawal ka jawab de. Bina iske built-in madad chalti hai.", where="Kisi bhi AI provider ka API key. Free local model chahiye to Ollama (base URL http://localhost:11434/v1)."),
        dict(key="heartbeat", title="Uptime alert (optional)", required=False, done=bool(S.get(db, "heartbeat_url", "")), href="/system", link="System",
             what="healthchecks.io ya UptimeRobot ka free ping URL.", where="Wahan check banao, ping URL copy karke System page par daalo. Server band hone par wo tumhe batayenge."),
        dict(key="vps", title="Apne VPS par host karo (optional)", required=False, done=S.get(db, "vps_state", "") == "ok", href="/vpshost", link="VPS Hosting",
             what="Apna koi bhi Windows ya Linux VPS, uske SSH/RDP credentials se - poora project us par deploy ho jata hai.",
             where="VPS Hosting page par VPS ka IP/host, username aur password (ya SSH key) daalo, 'Test connection' dabao, phir 'Deploy' dabao. Vercel+Render wale hosting step (upar) ka alternative hai, dono zaroori nahi."),
        dict(key="start", title="Start dabao (autonomous)", required=True, done=S.get_bool(db, "engine_started_once") and not S.get_bool(db, "paused"), href="/", link="Upar ka Start button",
             what="Upar strip mein Start dabao. Phir sab kuch apne aap chalta hai.", where="Pehle Rehearsal mode mein dekho ki sab sahi chal raha hai."),
        dict(key="live", title="Live jao (rehearsal band)", required=True, done=not S.get_bool(db, "dry_run"), href="/settings#go-live", link="Settings > Go live",
             what="Rehearsal band karne par asli orders supplier ko jaate hain.", where="Pehle ek chhota test order rehearsal mein chalao, phir approval threshold chhota rakh kar live jao. Guide page ka 'Live jaane ka checklist' dekho."),
    ]
    if MODE.is_affiliate(db):
        S_ = _affiliate_steps(db, S_)
    return S_


def _affiliate_steps(db: Session, all_steps: list[dict]) -> list[dict]:
    """Affiliate business: no supplier, shipping or live-orders steps. Programs, product feed and the networks' earnings API come first."""
    keep = {s["key"]: s for s in all_steps if s["key"] in ("login", "switchboard", "hosting", "fx", "telegram", "email", "ai", "heartbeat", "pod", "ebook", "vps")}
    progs = db.query(Connection).filter(Connection.kind == "affiliate", Connection.enabled.is_(True)).all()
    earn = [c for c in progs if c.type in ("aff_awin", "aff_impact", "aff_cj_affiliate") and c.secrets_enc]
    aff_products = db.query(Product).filter(Product.kind == "affiliate").count()
    new = [
        dict(key="programs", title="Affiliate program jodo", required=True, done=any(c.last_status == "ok" for c in progs), href="/programs", link="Programs",
             what="Kam se kam ek program (Awin, CJ Affiliate, impact, Amazon, eBay, Rakuten ...) jahan tumhara affiliate account approve ho chuka ho.",
             where="Programs page par apna program chuno, uska signup link wahin hai. Account approve hone ke baad feed link ya API keys daalo aur 'Test' dabao."
                   + (" Abhi program jura hai par test pass nahi hua: Connect page par error dekho." if progs and not any(c.last_status == "ok" for c in progs) else "")),
        dict(key="aff_products", title="Partner products", required=True, done=aff_products > 0, href="/programs", link="Programs",
             what="Website par dikhane ke liye partner products.", where="Programs page par 'Abhi import karo' dabao, ya Affiliate agent har ghante khud laata hai (keywords wahin set hote hain)."),
        dict(key="earn_api", title="Kamai ki API (Awin / impact / CJ)", required=False, done=bool(earn), href="/programs", link="Programs",
             what="Network ka API token, taaki asli commission dashboard par dikhe (hum andaza nahi lagate).",
             where="Awin: Account > API Credentials. impact: Settings > API. CJ: developers.cj.com par Personal Access Token. Token program ke form mein 'earnings ke liye' wale box mein daalo."),
    ]
    order = ["login", "switchboard", "programs", "aff_products", "earn_api", "pod", "ebook", "hosting", "vps", "fx", "telegram", "email", "ai", "heartbeat"]
    pool = {**keep, **{n["key"]: n for n in new}}
    out = [pool[k] for k in order if k in pool]
    out.append(dict(key="start", title="Start dabao (autonomous)", required=True, done=S.get_bool(db, "engine_started_once") and not S.get_bool(db, "paused"), href="/", link="Upar ka Start button",
                    what="Upar strip mein Start dabao: dukaan online hoti hai, agents products laate hain aur kamai sync karte hain.",
                    where="Koi supplier ya CJ key nahi chahiye. Dukaan par sirf 'Buy at ...' links hote hain."))
    return out
