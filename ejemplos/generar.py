"""Crea dos archivos de ventas con los problemas típicos de la vida real: python ejemplos/generar.py"""
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

azar, hoy, aqui = random.Random(2027), date.today(), Path(__file__).parent
PRODUCTOS = [("CAF-250", "Café de origen 250 g", "Café", 21000), ("CAF-500", "Café de origen 500 g", "Café", 38000),
             ("V60-100", "Filtros V60", "Accesorios", 19500), ("PRE-350", "Prensa francesa", "Equipos", 74000),
             ("MOL-MAN", "Molino manual", "Equipos", 168000), ("TAZ-CER", "Taza de cerámica", "Accesorios", 32000)]
CIUDADES = ["Bogotá", "bogota", "BOGOTÁ D.C.", "Medellín", "Medellin", "Cali", "Bucaramanga", "bucaramanga "]


def filas(n: int, inicio: int, dias: int):
    anterior, dia, ciudad = None, hoy, ""
    for i in range(n):
        if i % 2 == 0:  # cada pedido lleva dos productos distintos
            anterior, dia, ciudad = None, hoy - timedelta(days=int(dias * azar.random() ** 1.3)), azar.choice(CIUDADES)
        while (elegido := azar.choices(PRODUCTOS, [6, 5, 4, 2, 1, 3])[0]) == anterior:
            pass
        anterior = elegido
        sku, nombre, categoria, precio = elegido
        yield [f"P{inicio + i // 2:05d}", dia, sku, nombre, categoria, ciudad, azar.randint(1, 4), precio]


# CSV de la tienda: punto y coma, fechas DD/MM/AAAA, precios con puntos de miles y en Windows-1252
lineas = ["N° Pedido;Fecha venta;Código;Descripción;Línea;Ciudad;Cant.;Valor unitario;Moneda"]
for p, d, s, nom, cat, c, q, v in filas(900, 1, 175):
    lineas.append(f"{p};{d:%d/%m/%Y};{s};{nom};{cat};{c};{q};$ {v:,.0f};COP".replace(",", "."))
for i, malo in [(40, (1, "31/02/2026")), (95, (6, "-2")), (180, (6, "dos")), (260, (2, "")), (333, (7, "gratis")),
                (410, (8, "XYZ")), (555, (1, f"{hoy + timedelta(days=90):%d/%m/%Y}")), (700, (0, ""))]:
    partes = lineas[i].split(";")
    partes[malo[0]] = malo[1]
    lineas[i] = ";".join(partes)
lineas.append(lineas[500])  # una línea pegada dos veces
partes = lineas[800].split(";")
partes[7] = "$ 2.100.000"  # un cero de más
lineas[800] = ";".join(partes)
(aqui / "ventas-tienda.csv").write_bytes("\r\n".join(lineas).encode("cp1252"))

# Excel de la tienda en línea: otras columnas y precios en dólares
web = pd.DataFrame(filas(260, 50001, 170), columns=["order_id", "date", "sku", "product", "category", "city", "qty", "price"])
web["price"], web["currency"] = (web["price"] / 4000).round(2), "USD"
web.to_excel(aqui / "ventas-web.xlsx", index=False)
print("Listos ventas-tienda.csv y ventas-web.xlsx")
