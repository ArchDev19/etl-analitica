import io

import pandas as pd
import pytest

from app.transformar import ArchivoInvalido, _numero, leer, procesar

HOY = pd.Timestamp("2026-12-18")
ENCABEZADO = "pedido,fecha,sku,producto,cantidad,precio\n"


def uno(linea: str, encabezado: str = ENCABEZADO):
    _, r = procesar("a.csv", (encabezado + linea).encode(), HOY)
    return r


@pytest.mark.parametrize(("texto", "valor"), [
    ("18500", 18500), ("$ 18.500", 18500), ("1.234.567", 1234567), ("1.234,50", 1234.5), ("1,234.50", 1234.5),
    ("12,5", 12.5), ("12.50", 12.5), ("US$ 9.99", 9.99), ("-3", -3), ("gratis", None), ("", None), ("1-2", None),
])
def test_numeros_de_distintos_paises(texto, valor):
    assert _numero(texto) == valor


@pytest.mark.parametrize(("texto", "esperada"), [
    ("2026-03-04", "2026-03-04"), ("04/03/2026", "2026-03-04"), ("4-3-2026", "2026-03-04"),
    ("2026-03-04 15:30:00", "2026-03-04"), ("31/02/2026", None), ("03/25/2026", None), ("ayer", None),
])
def test_las_fechas_son_dia_primero(texto, esperada):
    r = uno(f"P1,{texto},A,Café,1,100")
    assert [str(f.date()) for f in r.validas["fecha"]] == ([esperada] if esperada else [])


def test_reconoce_columnas_separador_y_codificacion():
    csv = "N° Pedido;Fecha venta;Código;Descripción;Cant.;Valor unitario\n0007;01/12/2026;a-1;Café  molido;2;$ 18.500\n"
    leidas, r = procesar("x.csv", csv.encode("cp1252"), HOY)
    fila = r.validas.iloc[0]
    assert leidas == 1
    assert (fila.pedido, fila.sku, fila.producto, fila.cantidad, fila.precio, fila.moneda) == (
        "0007", "A-1", "Café molido", 2, 18500, "COP")


def test_unifica_ciudades_escritas_de_varias_formas():
    lineas = "\n".join(f"P{i},2026-01-01,A,Café,1,100,{c}" for i, c in enumerate(
        ["bogota", "BOGOTÁ", "Bogotá D.C.", " Bogota ", "cali", ""]))
    r = uno(lineas, ENCABEZADO.strip() + ",ciudad\n")
    assert list(r.validas["ciudad"]) == ["Bogotá"] * 4 + ["Cali", "Sin ciudad"]


def test_una_fila_mala_no_detiene_a_las_demas_y_junta_sus_errores():
    r = uno("P1,2026-01-01,A,Café,1,100\n,2099-01-01,A,Café,1.5,gratis\nP3,2026-01-01,A,Café,0,5")
    assert list(r.validas["pedido"]) == ["P1"]
    assert list(r.rechazadas["fila"]) == [3, 4]
    assert r.rechazadas["errores"][0] == [
        "falta pedido", "la fecha está en el futuro", "la cantidad debe ser un entero mayor que cero", "precio no válido"]
    assert r.rechazadas["datos"][0]["precio"] == "gratis"


def test_de_las_repetidas_queda_la_ultima():
    r = uno("P1,2026-01-01,A,Café,1,100\nP1,2026-01-01,A,Café,5,100")
    assert list(r.validas["cantidad"]) == [5]
    assert len(r.rechazadas) == 1


def test_excel_conserva_fechas_y_codigos():
    salida = io.BytesIO()
    pd.DataFrame({"pedido": ["007"], "fecha": [pd.Timestamp("2026-03-04")], "sku": [123], "producto": ["Té"],
                  "cantidad": [2], "precio": [9.5]}).to_excel(salida, index=False)
    _, r = procesar("a.xlsx", salida.getvalue(), HOY)
    fila = r.validas.iloc[0]
    assert (fila.pedido, str(fila.fecha.date()), fila.sku, fila.precio) == ("007", "2026-03-04", "123", 9.5)


@pytest.mark.parametrize(("contenido", "mensaje"), [
    (b"", "vacío"), (b"\x00\x01\x02", "CSV o Excel"), (b"PK\x03\x04basura", "dañado"), (b"a,b\n1,2\n", "Faltan columnas"),
    (ENCABEZADO.encode(), "no tiene filas"), (b"a,b\n1,2\n1,2,3,4\n", "más columnas"),
])
def test_archivos_que_no_sirven(contenido, mensaje):
    with pytest.raises(ArchivoInvalido, match=mensaje):
        procesar("a.csv", contenido, HOY)


def test_no_adivina_tipos():
    assert leer("a.csv", b"pedido,x\n007,NA\n").iloc[0].to_list() == ["007", "NA"]
