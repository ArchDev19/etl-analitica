# Procesamiento y análisis de datos (ETL)

Recibe archivos de ventas en CSV o Excel, los limpia, valida cada fila, los guarda y genera reportes en dólares con
tasas de cambio que consulta cada día a una API externa.

**Python 3.13, FastAPI, pandas, PostgreSQL 17, Celery, Redis, Docker**

**Demostración en línea:** https://archdev19.github.io/portafolio-web/demos/etl-analitica/ — una consola para probar los endpoints en el navegador, con un recorrido guiado. Las respuestas las da una simulación que sigue las reglas del servidor (está en `demo-web/`); el servidor real es el de este repositorio.

## Probarlo

```bash
docker compose up --build -d
docker compose exec api python -m app.demo   # genera dos archivos con errores típicos, los carga y muestra el resultado
```

Documentación interactiva en http://127.0.0.1:8105/docs (clave `clave-local`)

## Pruebas

```bash
docker compose --profile tests run --build --rm tests
```

41 pruebas, con PostgreSQL, Redis y un trabajador de Celery reales. Una carga 100.000 filas.

## El recorrido de un archivo

```
subir ─► se guarda el original ─► Celery ─► leer ─► normalizar ─► validar ─┬─► ventas (COPY + upsert)
                                                                          └─► rechazos, con su motivo
```

**Entiende archivos reales.** Reconoce las columnas aunque cambien de nombre («N° Pedido», `order_id`, «Factura»),
detecta separador y codificación, y lee `$ 18.500`, `1.234,50` y `1,234.50`. Las fechas son siempre día primero.

**Una fila mala no detiene a las demás.** Cada rechazo guarda su número de fila, los datos originales y *todos* sus
errores. `GET /cargas/{id}/rechazos.csv` devuelve solo esas filas para corregirlas y volver a subirlas.

**Repetir es seguro.** El mismo archivo se reconoce por su huella, y la misma línea (pedido + SKU) se actualiza en vez
de duplicarse. Si un trabajador se cae a mitad, la tarea vuelve a la cola y el resultado se guarda completo o no se guarda.

**Reportes.** Totales, variación frente al período anterior, grupos por fecha, categoría y ciudad, más vendidos y
precios atípicos (comparados con la mediana del producto). En JSON o en Excel.

**Automático.** Celery beat actualiza las tasas a las 6:15 y cada dos minutos rescata las cargas que no llegaron a la cola.

## Decisiones que conviene conocer

- Un solo separador seguido de tres cifras se toma como de miles: `18.500` es dieciocho mil quinientos.
- Cada venta usa la última tasa conocida a su fecha; si no hay una anterior, la primera posterior. Las ventas sin
  ninguna tasa no suman y el reporte dice cuántas son.
