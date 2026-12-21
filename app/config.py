from pydantic_settings import BaseSettings


class Config(BaseSettings):
    database_url: str
    redis_url: str
    api_key: str
    max_mb: int = 50
    max_filas: int = 500_000
    # Tasas de cambio abiertas y sin clave, actualizadas a diario.
    tasas_url: str = "https://open.er-api.com/v6/latest/USD"
    monedas: tuple[str, ...] = ("COP", "USD", "EUR", "MXN", "PEN", "CLP")


config = Config()  # type: ignore[call-arg]
