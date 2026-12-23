from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

SCHEMA = "cheapedeal"


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC datetime (stored naive so SQLite and Postgres behave the same)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalise_url(url: str) -> str:
    """Accept what hosts hand out: postgres:// (Heroku style), postgresql://, and Neon's pooled host (-pooler). The pooler refuses the
    `options` start-up parameter we use for the schema, so use the direct host of the same database."""
    url = (url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("postgresql") and ".neon.tech" in url:
        url = re.sub(r"(@ep-[a-z0-9-]+?)-pooler(\.)", r"\1\2", url)
    return url


def ipv4_args(url: str) -> dict:
    """v24.76: Render cannot reach IPv6 ("Network is unreachable"). If the database host has an IPv4 address, hand it to libpq as
    `hostaddr` (the host name is still used for TLS), so it never tries the IPv6 one. No IPv4 / lookup fails = empty (unchanged)."""
    import os
    import socket
    from sqlalchemy.engine import make_url

    if os.environ.get("DB_FORCE_IPV4", "1") in ("0", "false", "no"):
        return {}
    try:
        host = make_url(url).host
        if not host or re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", host):
            return {}
        for fam, _, _, _, addr in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM):
            return {"hostaddr": addr[0]}
    except Exception:
        pass
    return {}


def make_engine(url: str) -> Engine:
    url = normalise_url(url)
    if url.startswith("postgresql"):
        v4 = {} if "supabase." in url or "pooler" in url else ipv4_args(url)  # pooler/Supabase hosts are IPv4 already; hostaddr would break their TLS/tenant routing
        bootstrap = create_engine(url, pool_pre_ping=True, connect_args=dict(v4))
        with bootstrap.begin() as c:
            c.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        bootstrap.dispose()
        eng = create_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=240,  # v24.55: Neon closes idle connections after a few minutes; never reuse an old one
            connect_args=dict(v4),
        )
        from sqlalchemy import event

        @event.listens_for(eng, "connect")
        def _search_path(dbapi_conn, _):  # v24.76: SET instead of the `options` start-up parameter, so poolers (Supabase, Neon -pooler) work too
            cur = dbapi_conn.cursor()
            cur.execute(f"SET search_path TO {SCHEMA}")
            cur.close()
            dbapi_conn.commit()

        return eng
    if url.startswith("sqlite"):
        from sqlalchemy import event

        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 20})

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # WAL: readers (the live dashboard) never block the writer
            cur = dbapi_conn.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass
            cur.close()

        return eng
    return create_engine(url)


FALLBACK_URL = "sqlite:///./cheapedeal-fallback.db"


class Database:
    fallback_reason = ""  # v24.76: set when the configured Postgres was unreachable at start-up and a local SQLite file is used instead

    def __init__(self, url: str):
        self.url = url
        try:
            self.engine = make_engine(url)
            if self.engine.dialect.name == "postgresql":
                with self.engine.connect() as c:  # fail NOW (not on the first customer request)
                    c.execute(text("SELECT 1"))
        except Exception as e:
            import logging
            import os

            if not normalise_url(url).startswith("postgresql") or os.getenv("DB_NO_FALLBACK") == "1":
                raise
            self.fallback_reason = f"{type(e).__name__}: {str(e).strip().splitlines()[0][:140] if str(e).strip() else ''}"
            logging.getLogger("cheapedeal").error("DATABASE_URL (postgres) unreachable - using local SQLite instead. %s", self.fallback_reason)
            self.url = os.getenv("FALLBACK_DB_URL", FALLBACK_URL)
            self.engine = make_engine(self.url)
        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False, autoflush=False)

    def create_all(self) -> None:
        from . import models  # noqa: F401  (register tables)

        Base.metadata.create_all(self.engine)
        self.add_missing_columns()

    _IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")  # table/column names here always come from our own model classes,
    # never from a request or a file, so this can't be reached by outside input - but the DDL below is still built
    # by string interpolation (ALTER TABLE needs identifiers, which cannot be bound as SQL parameters), so we check
    # each name against a strict allow-list shape as defense in depth: a name that doesn't match this is refused
    # loudly instead of being interpolated into SQL that runs regardless.

    def add_missing_columns(self) -> None:
        """Tiny forward-only migration: add columns that newer versions introduced to tables an older version created.
        Only adds nullable / defaulted columns, never drops or changes anything."""
        from sqlalchemy import inspect

        insp = inspect(self.engine)
        dialect = self.engine.dialect
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            if not self._IDENT.fullmatch(table.name):
                raise RuntimeError(f"Refusing to migrate table with an unexpected name: {table.name!r}")
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                if not self._IDENT.fullmatch(col.name):
                    raise RuntimeError(f"Refusing to add a column with an unexpected name: {col.name!r} on table {table.name!r}")
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(dialect)}'
                default = getattr(col.default, "arg", None) if col.default is not None else None
                if isinstance(default, bool):
                    ddl += " DEFAULT " + ("TRUE" if default else "FALSE") if dialect.name == "postgresql" else f" DEFAULT {int(default)}"
                elif isinstance(default, (int, float)):
                    ddl += f" DEFAULT {default}"
                elif isinstance(default, str):
                    ddl += " DEFAULT '" + default.replace("'", "''") + "'"
                with self.engine.begin() as c:
                    c.execute(text(ddl))

    def schema_missing(self) -> list[str]:
        """Columns this version's models have but the database lacks (empty = database matches the code). Look only.
        One reflection call for all tables (v24.36): asking table by table took longer than 15 s against a remote Neon database."""
        from sqlalchemy import inspect

        insp = inspect(self.engine)
        have = insp.get_multi_columns()  # {(schema, table): [columns]}
        by_name = {t: {c["name"] for c in cols} for (_, t), cols in have.items()}
        out = []
        for table in Base.metadata.sorted_tables:
            if table.name not in by_name:
                out.append(table.name)
                continue
            out += [f"{table.name}.{c.name}" for c in table.columns if c.name not in by_name[table.name]]
        return out

    def drop_all(self) -> None:  # tests only
        Base.metadata.drop_all(self.engine)

    @contextmanager
    def session(self):
        s: Session = self.SessionLocal()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()
