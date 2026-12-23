"""Supabase ko Render ka database banao (v24.76).  Chalao: set_database.bat  (ya: python scripts/set_database.py)

Poochta hai: Supabase Project ref + database password. Phir khud sahi Session-pooler address dhoondhta hai (saare regions try karta hai),
connect karke check karta hai, final DATABASE_URL clipboard par copy karta hai, aur (agar RENDER_API_KEY set ho) Render me khud daal deta hai.
Password kahin save nahi hota - na file me, na GitHub par.  Project ref: Supabase dashboard ke URL me (supabase.com/dashboard/project/<REF>)
ya Project Settings > General > Reference ID.
"""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

REGIONS = ["ap-south-1", "ap-southeast-1", "ap-southeast-2", "ap-northeast-1", "ap-northeast-2", "us-east-1", "us-east-2", "us-west-1", "us-west-2",
           "eu-west-1", "eu-west-2", "eu-west-3", "eu-central-1", "eu-central-2", "eu-north-1", "ca-central-1", "sa-east-1", "me-central-1", "af-south-1"]
PREFIXES = ["aws-0", "aws-1"]


def build(ref: str, pw: str, host: str, port: int = 5432) -> str:
    return f"postgresql://postgres.{ref}:{quote(pw, safe='')}@{host}:{port}/postgres?sslmode=require"


def try_host(ref: str, pw: str, host: str) -> str:
    """'' = works; otherwise a short reason (so 'wrong password' is told apart from 'tenant not found in this region')."""
    try:
        import psycopg
        with psycopg.connect(build(ref, pw, host), connect_timeout=8) as c:
            c.execute("select 1")
        return ""
    except Exception as e:
        return str(e).strip().splitlines()[0][:160] if str(e).strip() else type(e).__name__


def find(ref: str, pw: str, say=print) -> tuple[str, str]:
    hosts = [f"{p}-{r}.pooler.supabase.com" for r in REGIONS for p in PREFIXES]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda h: (h, try_host(ref, pw, h)), hosts))
    for h, why in res:
        if not why:
            return h, ""
    for h, why in res:  # a wrong-password answer means the region WAS right
        if "password" in why.lower() or "authentication" in why.lower():
            return "", f"Region mil gaya ({h}) par password galat hai. Supabase > Project Settings > Database > Reset database password karke dobara try karo."
    return "", "Koi region match nahi hua. Project ref sahi hai? (Dashboard ke URL me project/<REF>). Project 'paused' to nahi? Restore karo."


def push_to_render(url: str, say=print) -> bool:
    key = os.environ.get("RENDER_API_KEY", "").strip()
    sid = os.environ.get("RENDER_SERVICE_ID", "srv-dcb1rjavcj2c73bnnkc0")
    if not key:
        return False
    import json
    import urllib.request
    rq = urllib.request.Request(f"https://api.render.com/v1/services/{sid}/env-vars/DATABASE_URL", data=json.dumps({"value": url}).encode(), method="PUT",
                                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        urllib.request.urlopen(rq, timeout=30).read()
        say("Render me DATABASE_URL badal diya. Render khud redeploy karega (2-3 minute).")
        return True
    except Exception as e:
        say(f"Render me nahi daal paya ({type(e).__name__}). Neeche wala URL khud Render > Environment me daalo.")
        return False


def main() -> int:
    ref = (sys.argv[1] if len(sys.argv) > 1 else input("Supabase Project ref (jaise abcdefghijklmnop): ")).strip()
    ref = ref.replace("https://", "").split(".supabase.co")[0].split("/")[-1]
    pw = getpass.getpass("Database password (type karte waqt dikhega nahi): ")
    try:
        import psycopg  # noqa: F401
    except ImportError:
        print("psycopg install karo: pip install psycopg[binary]")
        return 1
    print("Sahi Supabase address dhoondh raha hun (1 minute tak)...")
    host, err = find(ref, pw)
    if not host:
        print(err)
        return 1
    url = build(ref, pw, host)
    print(f"Mil gaya: {host} - connect ho gaya.")
    done = push_to_render(url)
    try:
        subprocess.run(["clip"], input=url.encode(), check=True)
        print("DATABASE_URL clipboard par copy ho gaya.")
    except Exception:
        pass
    if not done:
        print("\nRender > cheaperdeals-api > Environment > DATABASE_URL me ye daalo (Ctrl+V), Save dabao:\n" + url)
    print("\nAb run_local.bat chalao: naya version Render par jayega aur site khulegi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
