"""Procesos automáticos con Celery. La lógica vive en transformar.py; aquí se cargan los datos y se lleva el estado."""
import logging
from uuid import UUID

import httpx2
from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_process_init
from psycopg import Connection, OperationalError
from psycopg.types.json import Jsonb

from .config import config
from .db import pool
from .transformar import ArchivoInvalido, Resultado, procesar

log = logging.getLogger(__name__)

celery = Celery("etl", broker=config.redis_url)
celery.conf.update(
    task_ignore_result=True,          # el resultado queda en PostgreSQL
    task_acks_late=True,              # si el trabajador muere a mitad, la tarea vuelve a la cola
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,     # las cargas son largas: que nadie acapare varias
    task_time_limit=900,
    broker_transport_options={"visibility_timeout": 1800},
    broker_connection_retry_on_startup=True,
    timezone="America/Bogota",
    beat_schedule={
        "tasas": {"task": "app.tareas.actualizar_tasas", "schedule": crontab(hour="6", minute="15")},
        "rescate": {"task": "app.tareas.rescatar", "schedule": 120},
    },
)


@worker_process_init.connect
def _abrir_pool(**_: object) -> None:
    pool.open()


COLUMNAS = ("pedido", "sku", "fecha", "producto", "categoria", "ciudad", "cantidad", "precio", "moneda")


def _guardar(c: Connection, carga_id: UUID, leidas: int, r: Resultado) -> None:
    """COPY a una tabla temporal y un solo INSERT … ON CONFLICT: cientos de miles de filas en segundos."""
    with c.cursor() as cur:
        cur.execute("CREATE TEMP TABLE nuevas (LIKE ventas INCLUDING DEFAULTS) ON COMMIT DROP")
        cur.execute("ALTER TABLE nuevas ALTER carga_id DROP NOT NULL")
        with cur.copy(f"COPY nuevas ({', '.join(COLUMNAS)}) FROM STDIN") as copia:
            for fila in r.validas[list(COLUMNAS)].itertuples(index=False, name=None):
                copia.write_row([fila[0], fila[1], fila[2].date(), *fila[3:]])
        cuenta = cur.execute(
            f"""
            WITH hecho AS (
                INSERT INTO ventas ({', '.join(COLUMNAS)}, carga_id)
                SELECT {', '.join(COLUMNAS)}, %s FROM nuevas
                ON CONFLICT (pedido, sku) DO UPDATE SET
                    fecha = excluded.fecha, producto = excluded.producto, categoria = excluded.categoria,
                    ciudad = excluded.ciudad, cantidad = excluded.cantidad, precio = excluded.precio,
                    moneda = excluded.moneda, carga_id = excluded.carga_id, actualizada_en = now()
                WHERE (ventas.fecha, ventas.producto, ventas.categoria, ventas.ciudad, ventas.cantidad, ventas.precio,
                       ventas.moneda) IS DISTINCT FROM (excluded.fecha, excluded.producto, excluded.categoria,
                       excluded.ciudad, excluded.cantidad, excluded.precio, excluded.moneda)
                RETURNING (xmax = 0) AS nueva
            )
            SELECT count(*) FILTER (WHERE nueva) AS nuevas, count(*) FILTER (WHERE NOT nueva) AS cambiadas FROM hecho
            """, [carga_id]).fetchone()
        cur.execute("DELETE FROM rechazos WHERE carga_id = %s", [carga_id])
        with cur.copy("COPY rechazos (carga_id, fila, errores, datos) FROM STDIN") as copia:
            for fila in r.rechazadas.itertuples(index=False):
                copia.write_row([carga_id, fila.fila, fila.errores, Jsonb(fila.datos)])
        cur.execute(
            """UPDATE cargas SET estado = %s, filas_leidas = %s, filas_validas = %s, filas_rechazadas = %s,
                 filas_nuevas = %s, filas_actualizadas = %s, error = NULL, terminada_en = now() WHERE id = %s""",
            ["con_errores" if len(r.rechazadas) else "lista", leidas, len(r.validas), len(r.rechazadas),
             cuenta["nuevas"], cuenta["cambiadas"], carga_id])


@celery.task(bind=True, max_retries=5)
def procesar_carga(self, carga_id: str) -> None:
    """Repetirla es seguro: la carga se bloquea, y el resultado se guarda completo o no se guarda."""
    try:
        with pool.connection() as c:
            carga = c.execute(
                "UPDATE cargas SET estado = 'procesando', iniciada_en = now() "
                "WHERE id = %s AND estado IN ('pendiente', 'procesando') RETURNING nombre, contenido",
                [carga_id]).fetchone()
        if carga is None:
            return
        leidas, resultado = procesar(carga["nombre"], carga["contenido"])
        with pool.connection() as c:
            # Dos copias de la misma tarea: la segunda espera aquí, ve que ya terminó y no repite.
            if c.execute("SELECT 1 FROM cargas WHERE id = %s AND estado = 'procesando' FOR UPDATE", [carga_id]).fetchone():
                _guardar(c, UUID(carga_id), leidas, resultado)
        log.info("Carga %s: %d válidas, %d rechazadas", carga_id, len(resultado.validas), len(resultado.rechazadas))
    except ArchivoInvalido as e:
        _fallar(carga_id, str(e))
    except OperationalError as e:
        raise self.retry(exc=e, countdown=2 ** self.request.retries) from e
    except Exception:
        log.exception("Carga %s", carga_id)
        _fallar(carga_id, "Error interno al procesar el archivo")


def _fallar(carga_id: str, mensaje: str) -> None:
    with pool.connection() as c:
        c.execute("UPDATE cargas SET estado = 'fallida', error = %s, terminada_en = now() WHERE id = %s",
                  [mensaje, carga_id])


@celery.task(autoretry_for=(httpx2.HTTPError,), retry_backoff=30, retry_backoff_max=1800, max_retries=6)
def actualizar_tasas() -> int:
    """Consulta la API externa de tasas de cambio y guarda las de hoy."""
    r = httpx2.get(config.tasas_url, timeout=15, follow_redirects=True)
    r.raise_for_status()
    datos = r.json()
    tasas = datos.get("rates", {}) if datos.get("result") == "success" else {}
    filas = [(m, float(tasas[m])) for m in config.monedas
             if m != "USD" and isinstance(tasas.get(m), int | float) and tasas[m] > 0]
    if not filas:
        raise ValueError("La API de tasas respondió sin datos útiles")
    with pool.connection() as c, c.cursor() as cur:
        cur.executemany(
            "INSERT INTO tasas (fecha, moneda, por_usd) VALUES (current_date, %s, %s) "
            "ON CONFLICT (moneda, fecha) DO UPDATE SET por_usd = excluded.por_usd", filas)
    return len(filas)


@celery.task
def rescatar() -> int:
    """Cargas guardadas que no llegaron a la cola, por ejemplo porque Redis no respondía al subirlas."""
    with pool.connection() as c:
        ids = [str(f["id"]) for f in c.execute(
            "SELECT id FROM cargas WHERE estado = 'pendiente' AND creada_en < now() - interval '2 minutes' "
            "OR estado = 'procesando' AND iniciada_en < now() - interval '30 minutes'")]
    for i in ids:
        procesar_carga.delay(i)
    return len(ids)
