"""Builds the load-test database exactly as production's was built: `alembic upgrade head`, then sql/enable_rls.sql, so
every request runs as the restricted ledgr_app role with Row-Level Security on.

    docker compose -f loadtest/docker-compose.yml run --rm tools python -m loadtest.setup_db

Refuses to touch any database that is not the throwaway one in loadtest/docker-compose.yml.
"""

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

BACKEND = Path(__file__).resolve().parents[1]
SAFE_HOSTS = {"loadtest-db", "localhost", "127.0.0.1"}


def guarded_url() -> str:
    """DATABASE_URL, but only if it names a local database called *loadtest*. Seeding creates thousands of accounts
    that share one known password, so this must never run against a real database."""
    raw = os.environ["DATABASE_URL"]
    url = make_url(raw)
    if url.host not in SAFE_HOSTS or "loadtest" not in (url.database or ""):
        sys.exit(f"Refusing: {url.host}/{url.database} is not the local load-test database.")
    return raw


def main() -> None:
    url = guarded_url()
    app_password = make_url(os.environ["APP_DATABASE_URL"]).password

    print("alembic upgrade head ...", flush=True)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, cwd=BACKEND)

    engine = create_engine(url, poolclass=NullPool)
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        print("sql/enable_rls.sql ...", flush=True)
        # Straight to the driver with no parameters: the script contains "%" (a RAISE format string).
        cur.execute((BACKEND / "sql" / "enable_rls.sql").read_text(encoding="utf-8"))
        # The script creates ledgr_app with a placeholder password; give it the one APP_DATABASE_URL uses.
        cur.execute(f"ALTER ROLE ledgr_app PASSWORD '{app_password}'")
        # Counts the SQL statements each request sends (loadtest/timings.py).
        cur.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        cur.close()
        raw.commit()
    finally:
        raw.close()
    engine.dispose()
    print("Database ready.")


if __name__ == "__main__":
    main()
