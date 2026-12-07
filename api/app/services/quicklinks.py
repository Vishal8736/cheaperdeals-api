"""Quick Links page (v24.20): "jaha se sabhi platforms ke api key mill jayenge free me" - Vishal's ask, verbatim.
One page, two kinds of button:

LIVE  - tumhara apna infra. Pulled straight from the settings this project already saves (host_vercel_url,
        host_render_url, host_repo, biz_shop_site, biz_content_site, ai_base_url) - if Vishal has actually deployed/
        connected something, the button opens THAT exact URL; if he hasn't yet, it falls back to the provider's
        own generic dashboard/signup page so the button is never dead.

REFERENCE - a static, hand-researched (web search, Nov 2026) catalog of every platform this project integrates
        with: where its own free-API-key / developer page is, in plain Hinglish, with the exact Base URL to paste
        into the AI Assistant page where that applies. This list is NOT settings-driven on purpose - these are
        signup pages for accounts Vishal may not have made yet, so there is nothing saved to read.

Nothing here reaches the network and nothing here is secret - nearly every URL is already public knowledge
(a company's own signup page). It exists purely so Vishal has one page of buttons instead of searching each time."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from . import business as BZ
from . import settings_service as S


@dataclass(frozen=True)
class RefLink:
    name: str
    desc: str
    url: str
    extra: str = ""  # e.g. the Base URL to paste on the AI Assistant page - shown as a small code line if set


REFERENCE: list[tuple[str, list[RefLink]]] = [
    ("AI model - free API key", [
        RefLink("Groq Cloud", "Bahut tez (LPU chips) aur free tier generous hai, credit card nahi chahiye. Key banao, phir AI Assistant page par Base URL + key daal do.",
                "https://console.groq.com/keys", "Base URL: https://api.groq.com/openai/v1"),
        RefLink("Google AI Studio (Gemini)", "Google ka Gemini, free tier ke saath. Google account se sign in karte hi key mil jaati hai.",
                "https://aistudio.google.com/apikey", "Base URL: https://generativelanguage.googleapis.com/v1beta/openai/"),
        RefLink("OpenRouter", "Ek hi key se 300+ model, inme kai free hain (naam ke aage ':free'). Free models ke liye card bhi nahi chahiye.",
                "https://openrouter.ai/keys", "Base URL: https://openrouter.ai/api/v1"),
        RefLink("Mistral AI (La Plateforme)", "Mistral ka apna free 'Experiment' plan hai testing/kam-use ke liye.",
                "https://console.mistral.ai/api-keys", "Base URL: https://api.mistral.ai/v1"),
        RefLink("Cerebras Cloud", "Duniya ki sabse fast inference chips, free tier available hai. Console khulne par left side 'API Keys' mein jao.",
                "https://cloud.cerebras.ai", "Base URL: https://api.cerebras.ai/v1"),
        RefLink("Together AI", "Open-source models (Llama, DeepSeek, etc.), free/trial credit milta hai naye account par.",
                "https://api.together.ai/settings/projects/~current/api-keys", "Base URL: https://api.together.xyz/v1"),
    ]),
    ("Supplier aur Print-on-Demand", [
        RefLink("CJ Dropshipping", "Is project ka built-in supplier - maal yahi bhejta hai. Login karke 'My CJ Account' mein API/Authorization section se key milti hai.",
                "https://cjdropshipping.com"),
        RefLink("CJ ke developer docs", "Agar khud API test/samajhna ho to poora reference yahan hai.", "https://developers.cjdropshipping.com/"),
        RefLink("Printful", "Print-on-demand: tumhara design, wo print + ship karte hain. Dashboard > Settings > API se token milta hai.",
                "https://www.printful.com/dashboard/settings"),
        RefLink("Printify", "Printful jaisa hi, apna catalog/rates. Account > Connections se Personal Access Token milta hai.",
                "https://printify.com/app/account/connections"),
    ]),
    ("Affiliate aur open-market (30 networks)", [
        RefLink("Programs page (isi project mein)", "Ye alag se research karne ki zaroorat nahi - Amazon, eBay, Awin, Flipkart, ClickBank, Digistore24 jaise 30 networks ke signup button already is project ke andar hain.",
                "/programs"),
    ]),
    ("Ebook bikri", [
        RefLink("Gumroad", "Ebook ka external checkout + sales yahan se sync hoti hai. Settings > Advanced mein 'Create application' karke 'Generate access token' dabao.",
                "https://gumroad.com/settings/advanced#application-form"),
    ]),
    ("Payment gateway", [
        RefLink("Razorpay", "Dukaan par Card/UPI/NetBanking se payment lene ke liye. Dashboard > Account & Settings > API Keys > 'Generate Key'.",
                "https://dashboard.razorpay.com/app/keys"),
    ]),
    ("Email bhejne ke liye (App Password)", [
        RefLink("Gmail App Password", "Pehle Google Account mein 2-Step Verification ON karo, phir yahan se 16-akshar ka App Password banta hai (normal Gmail password yahan nahi chalega).",
                "https://myaccount.google.com/apppasswords"),
        RefLink("Outlook / Hotmail App Password", "Microsoft ke official steps: 2-step verification on karke App password banao.",
                "https://support.microsoft.com/help/12409"),
        RefLink("Zoho Mail App Password", "Zoho ke official steps App-specific password banane ke liye.",
                "https://help.zoho.com/portal/en/kb/articles/manage-application-specific-passwords"),
    ]),
    ("Trending niche (Print-on-demand ke liye)", [
        RefLink("YouTube Data API v3", "POD ke 'Trending niche' signal ke liye chahiye (sirf category padhta hai, koi naam/character nahi). Pehle API enable karo, phir neeche wali jagah se key banao.",
                "https://console.cloud.google.com/apis/library/youtube.googleapis.com", "Key yahan se banao: console.cloud.google.com/apis/credentials"),
    ]),
]


@dataclass(frozen=True)
class LiveLink:
    name: str
    desc: str
    url: str
    is_live: bool  # True = ye tumhara khud ka saved/deployed URL hai; False = sirf provider ka general dashboard/signup


def live_links(db: Session) -> list[LiveLink]:
    """Tumhara apna infra - jo bhi is project ne pehle se save/deploy kar rakha hai, uska asli URL; warna provider ka
    general dashboard (taaki button kabhi dead na ho)."""
    g = lambda k: S.get(db, k, "").strip()  # noqa: E731
    out: list[LiveLink] = []

    repo = g("host_repo")
    out.append(LiveLink("GitHub (code)", "Tumhara project ka repo." if repo else "Abhi code push nahi hua hai - yahan se account/login.",
                         repo or "https://github.com", bool(repo)))

    render = g("host_render_url")
    out.append(LiveLink("Render (backend)", "Tumhara live backend server." if render else "Abhi backend bana nahi - yahan se account/dashboard.",
                         render or "https://dashboard.render.com", bool(render)))

    vercel = g("host_vercel_url") or g("shop_site_url")
    out.append(LiveLink("Vercel (frontend hosting)", "Tumhari deployed website." if vercel else "Abhi deploy nahi hua - yahan se account/dashboard.",
                         vercel or "https://vercel.com/dashboard", bool(vercel)))

    shop_site = BZ.site_of(db, "shop")
    if shop_site:
        out.append(LiveLink("Shop website", "Dropshipping + Print-on-demand wali dukaan.", shop_site, True))
    content_site = BZ.site_of(db, "content")
    if content_site:
        out.append(LiveLink("Content website", "Affiliate + Ebook wali site.", content_site, True))

    out.append(LiveLink("Neon (database)", "Tumhara database console - yahan se dekh sakte ho, isme koi settings yahan save nahi hoti.", "https://console.neon.tech", False))

    base_url = g("ai_base_url")
    out.append(LiveLink("AI model console", ("Tumhara connected AI provider: " + base_url) if base_url else "Abhi koi AI model connect nahi kiya - AI Assistant page par jao.",
                         base_url if base_url.startswith(("http://", "https://")) else "/assistant", bool(base_url)))
    return out
