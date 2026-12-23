"""Copy every table from one database to another (v24.76): moving off Neon to a free Postgres (Supabase etc.).

    python scripts/db_copy.py "<OLD database url>" "<NEW database url>"

Safe: only READS the old database, creates missing tables/columns on the new one, skips tables that already have rows there.
If the old database cannot be reached (e.g. Neon quota used up) it says so and changes nothing - start fresh on the new one.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))


def copy(src_url: str, dst_url: str, batch: int = 500, say=print) -> dict:
    from sqlalchemy import insert, select, text

    from app.db import Base, Database

    try:
        src = Database(src_url)
        with src.engine.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:
        say(f"Purana database nahi khula ({type(e).__name__}). Kuch copy nahi hua - naye database par fresh start hoga.")
        return {"ok": False, "copied": {}}
    dst = Database(dst_url)
    dst.create_all()
    done: dict[str, int] = {}
    for table in Base.metadata.sorted_tables:
        try:
            with src.engine.connect() as sc, dst.engine.begin() as dc:
                if dc.execute(select(table).limit(1)).first() is not None:
                    say(f"  {table.name}: naye me pehle se data hai, skip")
                    continue
                n = 0
                res = sc.execution_options(stream_results=True).execute(select(table))
                cols = [c.name for c in table.columns]
                while True:
                    rows = res.fetchmany(batch)
                    if not rows:
                        break
                    dc.execute(insert(table), [dict(zip(cols, r)) for r in rows])
                    n += len(rows)
                done[table.name] = n
                say(f"  {table.name}: {n} rows")
        except Exception as e:  # one broken table must not stop the rest
            say(f"  {table.name}: skip ({type(e).__name__}: {str(e)[:120]})")
    return {"ok": True, "copied": done}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    r = copy(sys.argv[1], sys.argv[2])
    print("Ho gaya." if r["ok"] else "Copy nahi hua.")
