"""Put a backup made by Start (backups/neon-*.json.gz) back into a database.

    python scripts/restore_json_backup.py backups/neon-20261206-0700-v24.33.json.gz "postgresql://user:pass@host/db"            (adds rows that are missing)
    python scripts/restore_json_backup.py <file> <DATABASE_URL> --replace                                                       (empties each table first)

DATABASE_URL: Neon dashboard > your project > Connection string. Run it from the project folder with the same Python as the app.
Sealed secrets in the file can only be read by a server that uses the same SECRET_KEY as the one the backup came from."""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 2:
        print(__doc__)
        return 2
    from app.db import Database
    from app.services import ops
    data = json.loads(gzip.decompress(Path(args[0]).read_bytes()))
    db = Database(args[1])
    db.create_all()
    done = ops.import_json(db, data, replace="--replace" in argv)
    print("Wapas daale gaye rows:", {k: v for k, v in done.items() if v})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
