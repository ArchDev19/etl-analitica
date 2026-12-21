CREATE TYPE estado_carga AS ENUM ('pendiente', 'procesando', 'lista', 'con_errores', 'fallida');

-- El archivo original se conserva: si cambia una regla, se puede volver a procesar.
CREATE TABLE cargas (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    origen text NOT NULL,
    nombre text NOT NULL,
    sha256 text NOT NULL UNIQUE,
    contenido bytea NOT NULL,
    estado estado_carga NOT NULL DEFAULT 'pendiente',
    filas_leidas integer,
    filas_validas integer,
    filas_rechazadas integer,
    filas_nuevas integer,
    filas_actualizadas integer,
    error text,
    creada_en timestamptz NOT NULL DEFAULT now(),
    iniciada_en timestamptz,
    terminada_en timestamptz
);
CREATE INDEX ON cargas (creada_en DESC);

CREATE TABLE ventas (
    pedido text NOT NULL,
    sku text NOT NULL,
    fecha date NOT NULL,
    producto text NOT NULL,
    categoria text NOT NULL,
    ciudad text NOT NULL,
    cantidad integer NOT NULL CHECK (cantidad > 0),
    precio numeric(14,2) NOT NULL CHECK (precio >= 0),
    moneda char(3) NOT NULL,
    total numeric(16,2) GENERATED ALWAYS AS (cantidad * precio) STORED,
    carga_id uuid NOT NULL REFERENCES cargas,
    actualizada_en timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pedido, sku) -- la misma línea en dos archivos no se cuenta dos veces
);
CREATE INDEX ON ventas (fecha);

-- Cada fila que no pasó, tal como venía, con el motivo: se corrige en el origen y se vuelve a subir.
CREATE TABLE rechazos (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    carga_id uuid NOT NULL REFERENCES cargas ON DELETE CASCADE,
    fila integer NOT NULL,
    errores text[] NOT NULL,
    datos jsonb NOT NULL
);
CREATE INDEX ON rechazos (carga_id, fila);

-- Cuántas unidades de cada moneda equivalen a 1 USD en esa fecha.
CREATE TABLE tasas (
    fecha date NOT NULL,
    moneda char(3) NOT NULL,
    por_usd numeric(18,6) NOT NULL CHECK (por_usd > 0),
    PRIMARY KEY (moneda, fecha)
);

-- Ventas en dólares con la última tasa conocida a la fecha de la venta (los fines de semana no hay tasa nueva).
-- Si no hay ninguna anterior se usa la primera posterior; sin tasa, total_usd queda nulo y el reporte lo avisa.
CREATE VIEW ventas_usd AS
SELECT v.*, CASE WHEN v.moneda = 'USD' THEN v.total ELSE round(v.total / t.por_usd, 2) END AS total_usd
FROM ventas v
LEFT JOIN LATERAL (
    SELECT por_usd FROM tasas t WHERE t.moneda = v.moneda
    ORDER BY (t.fecha <= v.fecha) DESC, abs(t.fecha - v.fecha) LIMIT 1
) t ON true;
