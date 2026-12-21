"""Extraer, limpiar y validar. Son funciones puras: reciben bytes o tablas y no tocan la base ni la red."""
import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass

import pandas as pd

from .config import config

# Nombres con los que llegan las columnas según quién exporte el archivo (ya sin tildes ni mayúsculas).
COLUMNAS = {
    "pedido": {"pedido", "numero_pedido", "n_pedido", "no_pedido", "orden", "order_id", "factura"},
    "fecha": {"fecha", "fecha_venta", "fecha_pedido", "date"},
    "sku": {"sku", "codigo", "referencia", "ref", "codigo_producto"},
    "producto": {"producto", "nombre", "descripcion", "nombre_producto", "product"},
    "categoria": {"categoria", "linea", "category"},
    "ciudad": {"ciudad", "sede", "city"},
    "cantidad": {"cantidad", "cant", "unidades", "qty"},
    "precio": {"precio", "precio_unitario", "valor_unitario", "valor", "price"},
    "moneda": {"moneda", "divisa", "currency"},
}
OBLIGATORIAS = ("pedido", "fecha", "sku", "producto", "cantidad", "precio")
SIMBOLOS = {"$": "COP", "US$": "USD", "€": "EUR", "PESOS": "COP", "DOLARES": "USD", "EUROS": "EUR"}


class ArchivoInvalido(Exception):
    """El archivo entero no se puede usar. El mensaje es para quien lo subió."""


@dataclass
class Resultado:
    validas: pd.DataFrame
    rechazadas: pd.DataFrame  # columnas: fila, errores, datos


def sin_tildes(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def _clave(nombre: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", sin_tildes(str(nombre)).lower()).strip("_")


# ---------- extraer ----------
def leer(nombre: str, contenido: bytes) -> pd.DataFrame:
    """Todo se lee como texto: si pandas adivina los tipos, «007» pierde los ceros y las fechas cambian de orden."""
    if contenido.startswith(b"PK\x03\x04"):
        try:
            tabla = pd.read_excel(io.BytesIO(contenido), dtype=object, engine="openpyxl")
        except (ValueError, KeyError, zipfile.BadZipFile) as e:
            raise ArchivoInvalido("El archivo de Excel está dañado") from e
        # En Excel una fecha ya es una fecha: se pasa a ISO para que no haya dudas después.
        tabla = tabla.map(lambda v: v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else v)
        tabla = tabla.map(lambda v: "" if pd.isna(v) else str(v).removesuffix(".0"))
    elif b"\x00" in contenido[:4096]:
        raise ArchivoInvalido("Solo se aceptan archivos CSV o Excel (.xlsx)")
    else:
        texto = _decodificar(contenido)
        if not texto.strip():
            raise ArchivoInvalido("El archivo está vacío")
        try:
            tabla = pd.read_csv(io.StringIO(texto), sep=_separador(texto), dtype=str, keep_default_na=False)
        except (pd.errors.ParserError, csv.Error) as e:
            raise ArchivoInvalido("No se pudo leer el CSV: alguna fila tiene más columnas que el encabezado") from e
    if len(tabla) > config.max_filas:
        raise ArchivoInvalido(f"El archivo tiene más de {config.max_filas:,} filas".replace(",", "."))
    if tabla.empty:
        raise ArchivoInvalido("El archivo no tiene filas")
    return tabla


def _decodificar(contenido: bytes) -> str:
    for codificacion in ("utf-8-sig", "cp1252"):
        try:
            return contenido.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return contenido.decode("latin-1")


def _separador(texto: str) -> str:
    encabezado = texto.lstrip().split("\n", 1)[0]
    return max(";,\t|", key=encabezado.count)


# ---------- limpiar ----------
def _numero(texto: str) -> float | None:
    """Entiende 1.234,50 y 1,234.50. Un solo separador seguido de tres cifras se toma como de miles: 18.500 = 18500."""
    t = re.sub(r"[^\d.,\-]", "", texto)
    if not re.fullmatch(r"-?\d[\d.,]*", t):
        return None
    if "," in t and "." in t:
        decimal = max(t.rfind(","), t.rfind("."))
        t = re.sub(r"[.,]", "", t[:decimal]) + "." + t[decimal + 1:]
    elif re.fullmatch(r"-?\d{1,3}([.,]\d{3})+", t):
        t = re.sub(r"[.,]", "", t)
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _fechas(textos: pd.Series) -> pd.Series:
    """ISO o día primero, que es como se escribe en la región. Nunca mes primero."""
    iso = pd.to_datetime(textos.str.slice(0, 10), format="%Y-%m-%d", errors="coerce")
    partes = textos.str.extract(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b")
    dia_primero = pd.to_datetime(
        partes[2] + "-" + partes[1].str.zfill(2) + "-" + partes[0].str.zfill(2), format="%Y-%m-%d", errors="coerce")
    return iso.fillna(dia_primero)


def _texto(serie: pd.Series) -> pd.Series:
    return serie.str.replace(r"\s+", " ", regex=True).str.strip()


def normalizar(tabla: pd.DataFrame) -> pd.DataFrame:
    recibidas = {_clave(c): c for c in reversed(tabla.columns)}
    origen = {campo: next((recibidas[a] for a in sorted(alias, key=lambda a: a != campo) if a in recibidas), None)
              for campo, alias in COLUMNAS.items()}
    if faltan := [c for c in OBLIGATORIAS if origen[c] is None]:
        raise ArchivoInvalido(f"Faltan columnas: {', '.join(faltan)}. El archivo trae: {', '.join(map(str, tabla.columns))}")
    limpia = pd.DataFrame({campo: _texto(tabla[col]) if col is not None else "" for campo, col in origen.items()},
                          index=tabla.index)
    limpia["sku"] = limpia["sku"].str.upper()
    limpia["categoria"] = limpia["categoria"].str.capitalize().replace("", "Sin categoría")
    # «bogota», «BOGOTÁ» y «Bogotá D.C.» son la misma ciudad: se agrupan por clave y gana la escritura con tilde.
    limpia["ciudad"] = _unificar(limpia["ciudad"].str.replace(r",?\s*D\.?\s*C\.?$", "", regex=True, case=False))
    simbolo = limpia["moneda"].str.upper().map(lambda m: SIMBOLOS.get(sin_tildes(m), m))
    limpia["moneda"] = simbolo.replace("", "COP")
    return limpia


def _unificar(serie: pd.Series) -> pd.Series:
    titulo = serie.str.title()
    claves = titulo.map(_clave)
    mejor: dict[str, str] = {}
    for clave, valor in zip(claves, titulo, strict=True):
        if clave not in mejor or (sin_tildes(mejor[clave]) == mejor[clave] and sin_tildes(valor) != valor):
            mejor[clave] = valor
    return claves.map(mejor).replace("", "Sin ciudad")


# ---------- validar ----------
def validar(limpia: pd.DataFrame, original: pd.DataFrame, hoy: pd.Timestamp) -> Resultado:
    """Separa lo que sirve de lo que no. Una fila mala no detiene a las demás, y se anotan todos sus errores juntos."""
    t = limpia.copy()
    t["fecha"], cantidad = _fechas(limpia["fecha"]), limpia["cantidad"].map(_numero)
    t["precio"] = limpia["precio"].map(_numero).astype(float).round(2)
    cantidad = cantidad.astype(float)

    reglas: list[tuple[pd.Series, str]] = [(limpia[c] == "", f"falta {c}") for c in OBLIGATORIAS]
    reglas += [
        ((limpia["fecha"] != "") & t["fecha"].isna(), "fecha no válida (usa AAAA-MM-DD o DD/MM/AAAA)"),
        (t["fecha"] > hoy + pd.Timedelta(days=1), "la fecha está en el futuro"),
        (t["fecha"] < pd.Timestamp("2000-01-01"), "la fecha es anterior al año 2000"),
        ((limpia["cantidad"] != "") & (cantidad.isna() | (cantidad % 1 != 0) | (cantidad <= 0) | (cantidad > 1e6)),
         "la cantidad debe ser un entero mayor que cero"),
        ((limpia["precio"] != "") & (t["precio"].isna() | (t["precio"] < 0) | (t["precio"] >= 1e12)), "precio no válido"),
        (~t["moneda"].isin(config.monedas), "moneda desconocida"),
    ]
    repetidas = (limpia["pedido"] != "") & (limpia["sku"] != "") & limpia.duplicated(["pedido", "sku"], keep="last")
    reglas.append((repetidas, "el mismo pedido y SKU aparece más abajo; se usa la última fila"))

    errores = pd.Series([[] for _ in range(len(t))], index=t.index)
    for falla, mensaje in reglas:
        for i in t.index[falla.fillna(False)]:
            errores[i].append(mensaje)
    mala = errores.str.len() > 0
    rechazadas = pd.DataFrame({
        "fila": t.index[mala] + 2,  # la que se ve en Excel: cuenta desde 1 e incluye el encabezado
        "errores": errores[mala].to_list(),
        "datos": original[mala].rename(columns=str).to_dict("records"),
    })
    validas = t[~mala].copy()
    validas["cantidad"] = cantidad[~mala].astype(int)
    return Resultado(validas, rechazadas)


def procesar(nombre: str, contenido: bytes, hoy: pd.Timestamp | None = None) -> tuple[int, Resultado]:
    original = leer(nombre, contenido)
    return len(original), validar(normalizar(original), original, hoy or pd.Timestamp.today().normalize())
