import csv
import hashlib
import io
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Response, UploadFile
from fastapi.security import APIKeyHeader
from kombu.exceptions import OperationalError
from pydantic import BaseModel

from .config import config
from .db import migrar, pool
from .tareas import actualizar_tasas, procesar_carga

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def ciclo(_: FastAPI):
    migrar()
    with pool:
        with pool.connection() as c:
            hay_tasas = c.execute("SELECT 1 FROM tasas LIMIT 1").fetchone()
        if not hay_tasas:
            _encolar(actualizar_tasas)
        yield


def _clave(recibida: Annotated[str | None, Depends(APIKeyHeader(name="x-api-key", auto_error=False))]) -> None:
    if not secrets.compare_digest((recibida or "").encode(), config.api_key.encode()):
        raise HTTPException(401, "Falta la cabecera x-api-key o no es válida")


def _encolar(tarea, *args) -> None:
    try:
        tarea.apply_async(args, retry=False)
    except OperationalError:  # la carga ya está guardada; `rescatar` la recoge cuando vuelva Redis
        log.warning("Redis no responde: la tarea queda para el rescate")


app = FastAPI(title="ETL de ventas", version="1.0.0", lifespan=ciclo,
              description="Importa CSV y Excel, limpia y valida cada fila, y genera estadísticas.")
privada = {"dependencies": [Depends(_clave)]}


class Carga(BaseModel):
    id: UUID
    origen: str
    nombre: str
    estado: Literal["pendiente", "procesando", "lista", "con_errores", "fallida"]
    filas_leidas: int | None
    filas_validas: int | None
    filas_rechazadas: int | None
    filas_nuevas: int | None
    filas_actualizadas: int | None
    error: str | None
    creada_en: datetime
    terminada_en: datetime | None


CAMPOS = ", ".join(Carga.model_fields)


class Rechazo(BaseModel):
    fila: int
    errores: list[str]
    datos: dict[str, Any]


class Rechazos(BaseModel):
    total: int
    resumen: dict[str, int]
    items: list[Rechazo]


class Grupo(BaseModel):
    nombre: str
    unidades: int
    total_usd: Decimal


class Periodo(BaseModel):
    inicio: date
    pedidos: int
    unidades: int
    total_usd: Decimal


class Atipico(BaseModel):
    pedido: str
    fecha: date
    producto: str
    precio: Decimal
    precio_habitual: Decimal


class Reporte(BaseModel):
    desde: date
    hasta: date
    pedidos: int
    unidades: int
    total_usd: Decimal
    promedio_por_pedido_usd: Decimal
    variacion: float | None  # frente al período anterior de igual duración; 0.12 es +12 %
    ventas_sin_tasa: int
    por_periodo: list[Periodo]
    por_categoria: list[Grupo]
    por_ciudad: list[Grupo]
    mas_vendidos: list[Grupo]
    precios_atipicos: list[Atipico]


@app.post("/cargas", status_code=202, tags=["cargas"], **privada)
def subir(archivo: UploadFile, origen: str = "manual") -> Carga:
    """Guarda el archivo y responde; se procesa en segundo plano. Consulta su `estado`."""
    limite = config.max_mb * 1024 * 1024
    contenido = archivo.file.read(limite + 1)
    if len(contenido) > limite:
        raise HTTPException(413, f"El archivo supera los {config.max_mb} MB")
    if not contenido:
        raise HTTPException(422, "El archivo está vacío")
    with pool.connection() as c:
        fila = c.execute(
            f"INSERT INTO cargas (origen, nombre, sha256, contenido) VALUES (%s, %s, %s, %s) "
            f"ON CONFLICT (sha256) DO NOTHING RETURNING {CAMPOS}",
            [origen[:60], (archivo.filename or "archivo")[:200], hashlib.sha256(contenido).hexdigest(),
             contenido]).fetchone()
    if fila is None:
        raise HTTPException(409, "Ese mismo archivo ya se había cargado")
    _encolar(procesar_carga, str(fila["id"]))
    return fila


@app.get("/cargas", tags=["cargas"], **privada)
def listar(limite: Annotated[int, Query(ge=1, le=200)] = 50) -> list[Carga]:
    with pool.connection() as c:
        return c.execute(f"SELECT {CAMPOS} FROM cargas ORDER BY creada_en DESC LIMIT %s", [limite]).fetchall()


@app.get("/cargas/{carga_id}", tags=["cargas"], **privada)
def ver(carga_id: UUID) -> Carga:
    with pool.connection() as c:
        fila = c.execute(f"SELECT {CAMPOS} FROM cargas WHERE id = %s", [carga_id]).fetchone()
    if fila is None:
        raise HTTPException(404, "No existe esa carga")
    return fila


@app.post("/cargas/{carga_id}/reprocesar", status_code=202, tags=["cargas"], **privada)
def reprocesar(carga_id: UUID) -> Carga:
    """Vuelve a aplicar las reglas al archivo original. No duplica ventas."""
    with pool.connection() as c:
        fila = c.execute(
            f"UPDATE cargas SET estado = 'pendiente', creada_en = now(), terminada_en = NULL "
            f"WHERE id = %s AND estado NOT IN ('pendiente', 'procesando') RETURNING {CAMPOS}", [carga_id]).fetchone()
    if fila is None:
        raise HTTPException(409, f"No se puede reprocesar: está {ver(carga_id).estado}")
    _encolar(procesar_carga, str(carga_id))
    return fila


@app.get("/cargas/{carga_id}/rechazos", tags=["cargas"], **privada)
def rechazos(
    carga_id: UUID, limite: Annotated[int, Query(ge=1, le=500)] = 100, salto: Annotated[int, Query(ge=0)] = 0,
) -> Rechazos:
    """Las filas que no pasaron, con su número en el archivo y todos sus errores."""
    ver(carga_id)
    with pool.connection() as c:
        resumen = c.execute(
            "SELECT e AS error, count(*) AS n FROM rechazos, unnest(errores) e WHERE carga_id = %s "
            "GROUP BY e ORDER BY n DESC", [carga_id]).fetchall()
        total = c.execute("SELECT count(*) AS n FROM rechazos WHERE carga_id = %s", [carga_id]).fetchone()["n"]
        items = c.execute("SELECT fila, errores, datos FROM rechazos WHERE carga_id = %s ORDER BY fila LIMIT %s OFFSET %s",
                          [carga_id, limite, salto]).fetchall()
    return Rechazos(total=total, resumen={f["error"]: f["n"] for f in resumen}, items=items)


def _segura(valor: object) -> object:
    """Excel ejecuta como fórmula un texto que empieza por = + - @: se neutraliza con un apóstrofo."""
    return f"'{valor}" if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r") else valor


@app.get("/cargas/{carga_id}/rechazos.csv", tags=["cargas"], **privada)
def rechazos_csv(carga_id: UUID) -> Response:
    """El mismo archivo, solo con las filas malas y una columna de errores: se corrige y se vuelve a subir."""
    ver(carga_id)
    with pool.connection() as c:
        filas = c.execute("SELECT fila, errores, datos FROM rechazos WHERE carga_id = %s ORDER BY fila",
                          [carga_id]).fetchall()
    salida = io.StringIO()
    columnas = list(filas[0]["datos"]) if filas else []
    escritor = csv.writer(salida)
    escritor.writerow(["fila_original", "errores", *columnas])
    for f in filas:
        escritor.writerow([f["fila"], "; ".join(f["errores"]), *(_segura(f["datos"].get(c)) for c in columnas)])
    return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="rechazos-{carga_id}.csv"'})


@app.post("/tasas/actualizar", status_code=202, tags=["tasas"], **privada)
def pedir_tasas() -> dict[str, str]:
    _encolar(actualizar_tasas)
    return {"estado": "en cola"}


@app.get("/tasas", tags=["tasas"], **privada)
def ver_tasas() -> list[dict[str, Any]]:
    """La última tasa conocida de cada moneda, en unidades por dólar."""
    with pool.connection() as c:
        return c.execute("SELECT DISTINCT ON (moneda) moneda, fecha, por_usd FROM tasas "
                         "ORDER BY moneda, fecha DESC").fetchall()


def _reporte(desde: date | None, hasta: date | None, por: str) -> Reporte:
    with pool.connection() as c:
        if hasta is None:
            hasta = c.execute("SELECT coalesce(max(fecha), current_date) AS f FROM ventas").fetchone()["f"]
        desde = desde or hasta - timedelta(days=89)
        if desde > hasta:
            raise HTTPException(422, "«desde» debe ser anterior a «hasta»")
        rango = {"desde": desde, "hasta": hasta, "por": por, "antes": desde - (hasta - desde) - timedelta(days=1)}
        donde = "FROM ventas_usd WHERE fecha BETWEEN %(desde)s AND %(hasta)s"
        suma = "coalesce(sum(total_usd), 0)"

        g = c.execute(f"SELECT count(DISTINCT pedido) AS pedidos, coalesce(sum(cantidad), 0) AS unidades, "
                      f"{suma} AS total, count(*) FILTER (WHERE total_usd IS NULL) AS sin_tasa {donde}", rango).fetchone()
        anterior = c.execute("SELECT sum(total_usd) AS total FROM ventas_usd "
                             "WHERE fecha >= %(antes)s AND fecha < %(desde)s", rango).fetchone()["total"]
        periodos = c.execute(
            f"SELECT date_trunc(%(por)s, fecha)::date AS inicio, count(DISTINCT pedido) AS pedidos, "
            f"sum(cantidad) AS unidades, {suma} AS total_usd {donde} GROUP BY 1 ORDER BY 1", rango).fetchall()

        def grupo(columna: str, limite: int) -> list[dict]:
            return c.execute(f"SELECT {columna} AS nombre, sum(cantidad) AS unidades, {suma} AS total_usd {donde} "
                             f"GROUP BY 1 ORDER BY 3 DESC, 1 LIMIT {limite}", rango).fetchall()

        # Un precio a más de 5 desviaciones absolutas de la mediana de su producto suele ser un error de digitación.
        atipicos = c.execute("""
            WITH m AS (SELECT sku, moneda, percentile_cont(0.5) WITHIN GROUP (ORDER BY precio) AS mediana
                       FROM ventas GROUP BY 1, 2 HAVING count(*) >= 8),
                 d AS (SELECT sku, moneda, mediana,
                              percentile_cont(0.5) WITHIN GROUP (ORDER BY abs(precio::float - mediana)) AS mad
                       FROM ventas JOIN m USING (sku, moneda) GROUP BY 1, 2, 3)
            SELECT pedido, fecha, producto, precio, round(mediana::numeric, 2) AS precio_habitual
            FROM ventas JOIN d USING (sku, moneda)
            WHERE fecha BETWEEN %(desde)s AND %(hasta)s
              AND abs(precio::float - mediana) > 5 * greatest(1.4826 * mad, 0.05 * mediana)
            ORDER BY abs(precio::float - mediana) / greatest(mediana, 0.01) DESC LIMIT 20""", rango).fetchall()

        return Reporte(
            desde=desde, hasta=hasta, pedidos=g["pedidos"], unidades=g["unidades"], total_usd=g["total"],
            promedio_por_pedido_usd=round(g["total"] / g["pedidos"], 2) if g["pedidos"] else Decimal(0),
            variacion=round(float(g["total"] / anterior - 1), 4) if anterior else None, ventas_sin_tasa=g["sin_tasa"],
            por_periodo=periodos, por_categoria=grupo("categoria", 20), por_ciudad=grupo("ciudad", 20),
            mas_vendidos=grupo("producto", 10), precios_atipicos=atipicos)


Por = Literal["day", "week", "month"]


@app.get("/reportes/ventas", tags=["reportes"], **privada)
def reporte(desde: date | None = None, hasta: date | None = None, por: Por = "week") -> Reporte:
    """Sin fechas, los últimos 90 días con datos. Todo en dólares, con la tasa de cada fecha."""
    return _reporte(desde, hasta, por)


@app.get("/reportes/ventas.xlsx", tags=["reportes"], **privada)
def reporte_excel(desde: date | None = None, hasta: date | None = None, por: Por = "week") -> Response:
    r = _reporte(desde, hasta, por)
    resumen = [("Desde", r.desde), ("Hasta", r.hasta), ("Pedidos", r.pedidos), ("Unidades", r.unidades),
               ("Total (USD)", float(r.total_usd)), ("Promedio por pedido (USD)", float(r.promedio_por_pedido_usd)),
               ("Variación", r.variacion), ("Ventas sin tasa de cambio", r.ventas_sin_tasa)]
    hojas = {"Por período": r.por_periodo, "Por categoría": r.por_categoria, "Por ciudad": r.por_ciudad,
             "Más vendidos": r.mas_vendidos, "Precios atípicos": r.precios_atipicos}
    salida = io.BytesIO()
    with pd.ExcelWriter(salida, engine="openpyxl") as libro:
        pd.DataFrame(resumen, columns=["Indicador", "Valor"]).to_excel(libro, sheet_name="Resumen", index=False)
        for nombre, filas in hojas.items():
            tabla = pd.DataFrame([{k: float(v) if isinstance(v, Decimal) else _segura(v) for k, v in f.model_dump().items()}
                                  for f in filas])
            tabla.to_excel(libro, sheet_name=nombre, index=False)
        for hoja in libro.book.worksheets:
            hoja.freeze_panes = "A2"
            for columna in hoja.columns:
                hoja.column_dimensions[columna[0].column_letter].width = 4 + max(len(str(x.value or "")) for x in columna)
    return Response(
        salida.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="ventas_{r.desde}_{r.hasta}.xlsx"'})


@app.get("/salud", tags=["sistema"])
def salud() -> dict[str, str]:
    with pool.connection() as c:
        c.execute("SELECT 1")
    return {"estado": "ok"}
