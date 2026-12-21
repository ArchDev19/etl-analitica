from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import config

SQL = Path(__file__).parent.parent / "sql"
pool = ConnectionPool(config.database_url, min_size=0, max_size=10, open=False, kwargs={"row_factory": dict_row})


def migrar() -> None:
    with connect(config.database_url) as c:
        c.execute("SELECT pg_advisory_xact_lock(8105)")
        c.execute("CREATE TABLE IF NOT EXISTS migraciones (nombre text PRIMARY KEY, en timestamptz DEFAULT now())")
        hechas = {f[0] for f in c.execute("SELECT nombre FROM migraciones")}
        for archivo in sorted(SQL.glob("*.sql")):
            if archivo.name not in hechas:
                c.execute(archivo.read_text())  # type: ignore[arg-type]
                c.execute("INSERT INTO migraciones (nombre) VALUES (%s)", [archivo.name])
