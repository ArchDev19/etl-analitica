"""Genera y carga los archivos de ejemplo: docker compose exec api python -m app.demo"""
import runpy
import shutil
import tempfile
import time
from pathlib import Path

import httpx2

from .config import config


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        guion = shutil.copy(Path(__file__).parent.parent / "ejemplos/generar.py", tmp)
        runpy.run_path(guion)
        with httpx2.Client(base_url="http://127.0.0.1:8000", headers={"x-api-key": config.api_key}, timeout=60) as http:
            for archivo in (a for a in sorted(Path(tmp).iterdir()) if a.suffix in (".csv", ".xlsx")):
                r = http.post("/cargas", files={"archivo": (archivo.name, archivo.read_bytes())})
                if r.status_code == 409:
                    print(f"{archivo.name}: ya estaba cargado")
                    continue
                carga = r.raise_for_status().json()
                while carga["terminada_en"] is None:
                    time.sleep(0.2)
                    carga = http.get(f"/cargas/{carga['id']}").json()
                print(f"{archivo.name}: {carga['estado']}, {carga['filas_validas']} válidas, "
                      f"{carga['filas_rechazadas']} rechazadas")
                for error, n in http.get(f"/cargas/{carga['id']}/rechazos").json()["resumen"].items():
                    print(f"   {n} × {error}")
            for _ in range(60):  # la primera consulta de tasas sale al arrancar
                if http.get("/tasas").json():
                    break
                time.sleep(0.5)
            else:
                print("Aún no hay tasas de cambio (¿sin Internet?): las ventas en pesos no suman en el reporte")
            r = http.get("/reportes/ventas").raise_for_status().json()
            print(f"\n{r['desde']} a {r['hasta']}: {r['pedidos']} pedidos, {r['total_usd']} USD, variación {r['variacion']}")
            for c in r["por_ciudad"]:
                print(f"   {c['nombre']}: {c['total_usd']} USD")
            for a in r["precios_atipicos"]:
                print(f"   Precio atípico en {a['pedido']}: {a['precio']} (habitual {a['precio_habitual']})")


if __name__ == "__main__":
    main()
