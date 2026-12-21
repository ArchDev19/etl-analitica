import io
import time
from datetime import date, timedelta
from uuid import uuid4

import httpx2
import pandas as pd
import pytest
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient

from app import tareas
from app.db import pool
from app.main import app

ENCABEZADO = "pedido,fecha,sku,producto,categoria,ciudad,cantidad,precio,moneda\n"
AYER = date.today() - timedelta(days=1)


@pytest.fixture(scope="module")
def api():
    with TestClient(app, headers={"x-api-key": "clave-de-pruebas"}) as cliente:
        with pool.connection() as c:
            c.execute("INSERT INTO tasas VALUES (%s, 'COP', 4000) ON CONFLICT DO NOTHING", [AYER - timedelta(days=30)])
        tareas.celery.control.purge()
        # Trabajador de Celery real, sobre Redis real
        with start_worker(tareas.celery, perform_ping_check=False, pool="solo", loglevel="warning"):
            yield cliente


@pytest.fixture(autouse=True)
def limpiar(api):
    yield
    with pool.connection() as c:
        c.execute("TRUNCATE ventas, rechazos, cargas CASCADE")


def subir(api, lineas: str, nombre="ventas.csv", esperar=True) -> dict:
    r = api.post("/cargas", files={"archivo": (nombre, (ENCABEZADO + lineas).encode())})
    assert r.status_code == 202, r.text
    return terminar(api, r.json()["id"]) if esperar else r.json()


def terminar(api, carga_id: str) -> dict:
    limite = time.monotonic() + 30
    while time.monotonic() < limite:
        carga = api.get(f"/cargas/{carga_id}").json()
        if carga["terminada_en"]:
            return carga
        time.sleep(0.05)
    raise AssertionError("La carga no terminó")


def test_carga_completa(api):
    c = subir(api, f"P1,{AYER},A,Café,Café,bogotá,2,20000,COP\nP1,{AYER},B,Taza,Accesorios,bogotá,1,10,USD\n"
                   f"P2,{AYER},A,Café,Café,cali,x,20000,COP\n")
    assert (c["estado"], c["filas_leidas"], c["filas_validas"], c["filas_rechazadas"], c["filas_nuevas"]) == (
        "con_errores", 3, 2, 1, 2)
    malas = api.get(f"/cargas/{c['id']}/rechazos").json()
    assert (malas["total"], malas["items"][0]["fila"]) == (1, 4)
    r = api.get("/reportes/ventas").json()
    # 2 × 20.000 COP a 4.000 por dólar = 10, más 10 USD
    assert (r["pedidos"], r["unidades"], r["total_usd"]) == (1, 3, "20.00")


def test_volver_a_cargar_no_duplica(api):
    fila = f"P1,{AYER},A,Café,Café,Cali,2,20000,COP\n"
    subir(api, fila)
    assert api.post("/cargas", files={"archivo": ("otro.csv", (ENCABEZADO + fila).encode())}).status_code == 409
    c = subir(api, fila.replace(",2,", ",5,") + f"P2,{AYER},A,Café,Café,Cali,1,20000,COP\n")
    assert (c["filas_nuevas"], c["filas_actualizadas"]) == (1, 1)
    assert api.get("/reportes/ventas").json()["unidades"] == 6
    api.post(f"/cargas/{c['id']}/reprocesar")
    c = terminar(api, c["id"])
    assert (c["estado"], c["filas_nuevas"], c["filas_actualizadas"]) == ("lista", 0, 0)


def test_un_archivo_inservible_explica_por_que(api):
    r = api.post("/cargas", files={"archivo": ("a.csv", b"col1,col2\n1,2\n")})
    c = terminar(api, r.json()["id"])
    assert c["estado"] == "fallida"
    assert c["error"].startswith("Faltan columnas: pedido")


def test_los_rechazos_se_descargan_sin_formulas_peligrosas(api):
    c = subir(api, f"P1,{AYER},A,=HYPERLINK(1),Café,Cali,cero,1,COP\n")
    csv = api.get(f"/cargas/{c['id']}/rechazos.csv").text
    assert "'=HYPERLINK(1)" in csv and "la cantidad debe ser" in csv


def test_reporte_con_variacion_atipicos_y_ventas_sin_tasa(api):
    lineas = [f"N{i},{AYER},A,Café,Café,Cali,1,{100 + i % 3},USD" for i in range(12)]
    lineas += [f"V1,{AYER - timedelta(days=7)},A,Café,Café,Cali,6,101,USD", f"E1,{AYER},A,Café,Café,Cali,1,1010,USD",
               f"C1,{AYER},Z,Té,Té,Cali,1,900,CLP"]
    subir(api, "\n".join(lineas))
    r = api.get(f"/reportes/ventas?desde={AYER - timedelta(days=6)}&hasta={AYER}&por=day").json()
    assert r["ventas_sin_tasa"] == 1
    assert r["variacion"] == pytest.approx((1212 + 1010) / 606 - 1, abs=1e-3)
    assert [a["pedido"] for a in r["precios_atipicos"]] == ["E1"]
    assert api.get("/reportes/ventas?desde=2026-02-01&hasta=2026-01-01").status_code == 422


def test_el_excel_se_puede_abrir(api):
    subir(api, f"P1,{AYER},A,Café,Café,Cali,2,10,USD\n")
    r = api.get("/reportes/ventas.xlsx")
    hojas = pd.read_excel(io.BytesIO(r.content), sheet_name=None)
    assert hojas["Más vendidos"]["total_usd"].to_list() == [20]


def test_tasas_desde_la_api_externa(api, monkeypatch):
    respuestas = iter([
        httpx2.Response(200, json={"result": "success", "rates": {"COP": 4100.5, "EUR": 0.9, "JPY": 150, "MXN": -1}}),
        httpx2.Response(200, json={"result": "error"})])
    monkeypatch.setattr(tareas.httpx2, "get", lambda url, **_: setattr(
        r := next(respuestas), "request", httpx2.Request("GET", url)) or r)
    assert tareas.actualizar_tasas() == 2
    tasas = {t["moneda"]: float(t["por_usd"]) for t in api.get("/tasas").json()}
    assert tasas == {"COP": 4100.5, "EUR": 0.9}
    with pytest.raises(ValueError, match="sin datos"):
        tareas.actualizar_tasas()


def test_rescata_lo_que_no_llego_a_la_cola(api, monkeypatch):
    monkeypatch.setattr("app.main._encolar", lambda *_: None)  # como si Redis no respondiera
    c = subir(api, f"P1,{AYER},A,Café,Café,Cali,2,10,USD\n", esperar=False)
    with pool.connection() as con:
        con.execute("UPDATE cargas SET creada_en = now() - interval '5 minutes' WHERE id = %s", [c["id"]])
    assert tareas.rescatar() == 1
    assert terminar(api, c["id"])["estado"] == "lista"


def test_cien_mil_filas(api):
    lineas = "\n".join(f"{uuid4().hex[:12]},{AYER},S{i % 50},Producto {i % 50},Café,Cali,1,100,USD" for i in range(100_000))
    inicio = time.monotonic()
    c = subir(api, lineas)
    assert c["filas_nuevas"] == 100_000
    assert time.monotonic() - inicio < 30


def test_exige_la_clave(api):
    assert api.get("/cargas", headers={"x-api-key": "mala"}).status_code == 401
