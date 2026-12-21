// Simulación del ETL: el archivo se guarda, un trabajador lo lee, normaliza y valida fila por fila; las buenas
// se guardan (pedido + SKU se actualiza en vez de duplicarse) y las malas quedan con todos sus motivos.
// En el servidor real lo hacen pandas y Celery sobre PostgreSQL; las tasas se consultan cada día a una API externa.
const uuid = () => crypto.randomUUID()
const no = (estado, detail) => ({ estado, cuerpo: { detail } })
const ok = (cuerpo, estado = 200) => ({ estado, cuerpo })
const CLAVE = 'clave-local'
const plano = (t) => String(t).toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]/g, '')
const COLUMNAS = {
  pedido: ['pedido', 'npedido', 'nopedido', 'orderid', 'factura', 'order'], fecha: ['fecha', 'date', 'fechaventa'], sku: ['sku', 'codigo', 'referencia'],
  producto: ['producto', 'descripcion', 'item'], categoria: ['categoria', 'category', 'linea'], ciudad: ['ciudad', 'city', 'sede'],
  cantidad: ['cantidad', 'qty', 'unidades'], precio: ['precio', 'preciounitario', 'valorunitario', 'price'],
}
// COP por dólar en diciembre (en el servidor vienen de la API de tasas)
const TASAS = { '2026-12-01': 4012.5, '2026-12-08': 4038.2, '2026-12-15': 4061.9 }

const ARCHIVO_1 = `N° Pedido;Fecha;SKU;Producto;Categoría;Ciudad;Cantidad;Precio unitario
A-1001;02/12/2026;CAF-500;Café molido 500 g;Café;Bogotá;3;$ 28.000
A-1002;03/12/2026;TAZ-01;Taza de cerámica;Accesorios;Medellín;2;$ 18.500
A-1003;05/12/2026;CAF-500;Café molido 500 g;Café;Cali;1;$ 28.000
A-1004;31/11/2026;CAF-250;Café molido 250 g;Café;Bogotá;2;$ 15.000
A-1005;09/12/2026;MOL-02;Molino manual;Accesorios;Bogotá;-1;$ 120.000
A-1006;10/12/2026;CAF-500;Café molido 500 g;Café;Medellín;4;$ 280.000
A-1007;12/12/2026;FIL-100;Filtros de papel x100;Accesorios;Cali;5;
A-1008;14/12/2026;CAF-1K;Café en grano 1 kg;Café;Bogotá;2;$ 52.000`
const ARCHIVO_2 = `order_id,date,sku,item,category,city,qty,price
A-1008,14/12/2026,CAF-1K,Café en grano 1 kg,Café,Bogotá,3,"52,000.00"
A-1009,16/12/2026,PRE-01,Prensa francesa,Accesorios,Medellín,1,"95,500.00"
A-1010,17/12/2026,CAF-500,Café molido 500 g,Café,Cali,2,"28,000.00"`

export default {
  nombre: 'Procesamiento y análisis de datos (ETL)',
  descripcion: 'Recibe archivos de ventas en CSV o Excel, los limpia, valida cada fila, los guarda y genera reportes en dólares con tasas de cambio del día.',
  stack: ['Python 3.13', 'FastAPI', 'pandas', 'Celery', 'PostgreSQL 17', 'Redis', 'Docker'],
  repo: 'https://github.com/ArchDev19/etl-analitica',
  color: '#ffd166',
  iniciar: () => ({ cargas: [], ventas: new Map() }),
  cabeceras: () => ({ 'X-API-Key': CLAVE }),

  recorrido: [
    { titulo: 'Subir un CSV con errores típicos', explica: 'Separador «;», «$ 28.000», una fecha imposible, una cantidad negativa y un precio vacío.',
      peticion: { metodo: 'POST', ruta: '/cargas', cuerpo: { archivo: 'ventas-diciembre.csv', contenido: ARCHIVO_1 } } },
    { titulo: 'Ver cómo terminó', explica: 'Un trabajador la procesó en segundo plano.', peticion: { metodo: 'GET', ruta: (s) => `/cargas/${s.cargas[0]?.id}` } },
    { titulo: 'Ver las filas rechazadas', explica: 'Cada una con su número de fila, sus datos y todos sus errores.', peticion: { metodo: 'GET', ruta: (s) => `/cargas/${s.cargas[0]?.id}/rechazos` } },
    { titulo: 'Subir el mismo archivo otra vez', explica: 'Se reconoce por su huella: no se procesa dos veces.', peticion: { metodo: 'POST', ruta: '/cargas', cuerpo: { archivo: 'ventas-diciembre (1).csv', contenido: ARCHIVO_1 } } },
    { titulo: 'Subir otro con otro formato', explica: 'Columnas en inglés, «,» como separador y 52,000.00. El pedido A-1008 se actualiza, no se duplica.',
      peticion: { metodo: 'POST', ruta: '/cargas', cuerpo: { archivo: 'export-tienda-online.csv', contenido: ARCHIVO_2 } } },
    { titulo: 'Pedir el reporte en dólares', explica: 'Totales, grupos por categoría y ciudad, más vendidos y precios atípicos.', peticion: { metodo: 'GET', ruta: '/reportes/ventas?desde=2026-12-01&hasta=2026-12-31' } },
  ],

  endpoints: [
    { metodo: 'GET', ruta: '/cargas', resumen: 'Listar cargas' },
    { metodo: 'POST', ruta: '/cargas/{id}/reprocesar', resumen: 'Volver a procesar una carga', ejemplo: (s) => `/cargas/${s.cargas[0]?.id ?? '{id}'}/reprocesar` },
    { metodo: 'GET', ruta: '/tasas', resumen: 'Tasas de cambio guardadas' },
    { metodo: 'POST', ruta: '/cargas', resumen: 'Subir tu propio CSV', cuerpo: { archivo: 'mio.csv', contenido: 'Factura,Fecha,SKU,Producto,Categoría,Ciudad,Cantidad,Precio\nB-1,20/12/2026,TE-1,Té verde,Té,Bogotá,2,"$ 15.000"' } },
    { metodo: 'GET', ruta: '/salud', resumen: 'Estado del servicio', cabeceras: {} },
  ],

  atender(s, { metodo, ruta, cabeceras, cuerpo, consulta }) {
    if (ruta === '/salud') return ok({ estado: 'ok', base: 'ok', cola: 'ok' })
    if ((cabeceras['X-API-Key'] ?? cabeceras['x-api-key']) !== CLAVE) return no(401, 'Falta la clave de la API')
    let m
    if (metodo === 'POST' && ruta === '/cargas') {
      if (!cuerpo?.contenido) return no(422, 'Envía el archivo')
      const huella = cuerpo.contenido.length + ':' + [...cuerpo.contenido].reduce((h, c) => (Math.imul(h, 31) + c.charCodeAt(0)) | 0, 7)
      const previa = s.cargas.find((c) => c.huella === huella)
      if (previa) return ok({ ...resumen(previa), repetida: true, detail: 'Este archivo ya se cargó' }, 200)
      const c = { id: uuid(), archivo: cuerpo.archivo, huella, estado: 'pendiente', contenido: cuerpo.contenido, filas: 0, guardadas: 0, actualizadas: 0, rechazos: [] }
      s.cargas.push(c)
      procesarLuego(s, c)
      return ok(resumen(c), 202)
    }
    if (metodo === 'GET' && ruta === '/cargas') return ok(s.cargas.map(resumen))
    if ((m = /^\/cargas\/([^/]+)$/.exec(ruta)) && metodo === 'GET') {
      const c = s.cargas.find((x) => x.id === m[1])
      return c ? ok(resumen(c)) : no(404, 'Carga no encontrada')
    }
    if ((m = /^\/cargas\/([^/]+)\/rechazos$/.exec(ruta)) && metodo === 'GET') {
      const c = s.cargas.find((x) => x.id === m[1])
      return c ? ok({ total: c.rechazos.length, items: c.rechazos }) : no(404, 'Carga no encontrada')
    }
    if ((m = /^\/cargas\/([^/]+)\/reprocesar$/.exec(ruta)) && metodo === 'POST') {
      const c = s.cargas.find((x) => x.id === m[1])
      if (!c) return no(404, 'Carga no encontrada')
      Object.assign(c, { estado: 'pendiente', rechazos: [], guardadas: 0, actualizadas: 0 })
      procesarLuego(s, c)
      return ok(resumen(c), 202)
    }
    if (metodo === 'GET' && ruta === '/tasas') return ok(Object.entries(TASAS).map(([fecha, cop_por_usd]) => ({ fecha, moneda: 'COP', cop_por_usd })))
    if (metodo === 'GET' && ruta === '/reportes/ventas') return ok(reporte(s, consulta.get('desde') ?? '2000-01-01', consulta.get('hasta') ?? '2100-01-01'))
    return no(404, 'No existe esa ruta')
  },

  visual(s) {
    const c = s.cargas.at(-1)
    const r = reporte(s, '2000-01-01', '2100-01-01')
    const max = Math.max(1, ...r.por_categoria.map((x) => x.total_usd))
    return `${c ? `<div class="caja"><h3>Última carga: ${c.archivo}</h3>
      <div class="fila"><span>Estado</span><span class="etq ${c.estado === 'terminada' ? 'ok' : 'aviso'}">${c.estado}</span></div>
      <div class="fila"><span>Filas leídas</span><span class="mono">${c.filas}</span></div>
      <div class="fila"><span>Guardadas / actualizadas</span><span class="mono">${c.guardadas} / ${c.actualizadas}</span></div>
      <div class="fila"><span>Rechazadas</span><span class="mono">${c.rechazos.length}</span></div></div>` : '<p class="vacio">Aún no hay cargas.</p>'}
      ${r.por_categoria.length ? `<div class="caja"><h3>Ventas por categoría (USD)</h3><div class="barras">${r.por_categoria.map((x) => `<div class="barra"><span>${x.categoria}</span><i style="width:${(x.total_usd / max) * 100}%"></i><span>${x.total_usd.toFixed(2)}</span></div>`).join('')}</div></div>` : ''}
      <p class="suave" style="font-size:.82rem">Las filas buenas entran con COPY y upsert por pedido + SKU; si el trabajador se cae a mitad, la carga vuelve a la cola y se guarda completa o no se guarda.</p>`
  },
}

function procesarLuego(s, c) {
  setTimeout(() => { c.estado = 'procesando'; s.alCambiar?.() }, 400)
  setTimeout(() => { procesar(s, c); c.estado = 'terminada'; s.alCambiar?.() }, 1300)
}
function filasCsv(texto) {
  const lineas = texto.trim().split(/\r?\n/)
  const sep = [';', ',', '\t'].sort((a, b) => lineas[0].split(b).length - lineas[0].split(a).length)[0]
  const partir = (l) => (l.match(new RegExp(`("([^"]*)"|[^${sep}]*)(${sep}|$)`, 'g')) ?? []).slice(0, -1).map((x) => x.replace(new RegExp(`${sep}$`), '').replace(/^"|"$/g, '').trim())
  return [partir(lineas[0]), lineas.slice(1).map(partir)]
}
function numero(t) {
  let v = String(t ?? '').replace(/[$\s]|COP/g, '')
  if (!v) return NaN
  if (/^\d{1,3}(\.\d{3})+(,\d+)?$/.test(v)) v = v.replaceAll('.', '').replace(',', '.') // 1.234,50 y 18.500
  else if (/^\d{1,3}(,\d{3})+(\.\d+)?$/.test(v)) v = v.replaceAll(',', '') // 1,234.50
  else v = v.replace(',', '.')
  return Number(v)
}
function fecha(t) {
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(String(t).trim())
  if (!m) return null
  const d = new Date(Date.UTC(+m[3], +m[2] - 1, +m[1]))
  return d.getUTCDate() === +m[1] && d.getUTCMonth() === +m[2] - 1 ? d.toISOString().slice(0, 10) : null
}
function procesar(s, c) {
  const [cab, filas] = filasCsv(c.contenido)
  const idx = Object.fromEntries(Object.entries(COLUMNAS).map(([k, nombres]) => [k, cab.findIndex((h) => nombres.includes(plano(h)))]))
  c.filas = filas.length
  filas.forEach((f, i) => {
    const v = (k) => (idx[k] >= 0 ? f[idx[k]] : '')
    const errores = []
    const dia = fecha(v('fecha')), cantidad = numero(v('cantidad')), precio = numero(v('precio'))
    if (!v('pedido')) errores.push('Falta el número de pedido')
    if (!dia) errores.push(`Fecha inválida: «${v('fecha')}»`)
    if (!Number.isInteger(cantidad) || cantidad <= 0) errores.push('La cantidad debe ser un entero mayor que cero')
    if (!(precio > 0)) errores.push('Falta el precio o no es un número')
    if (errores.length) return c.rechazos.push({ fila: i + 2, datos: Object.fromEntries(cab.map((h, j) => [h, f[j] ?? ''])), errores })
    const clave = `${v('pedido')}|${v('sku')}`
    if (s.ventas.has(clave)) c.actualizadas++
    else c.guardadas++
    s.ventas.set(clave, { pedido: v('pedido'), fecha: dia, sku: v('sku'), producto: v('producto'), categoria: v('categoria'), ciudad: v('ciudad'), cantidad, precio, total_cop: cantidad * precio })
  })
}
function tasa(dia) {
  const antes = Object.keys(TASAS).filter((d) => d <= dia).sort().at(-1) ?? Object.keys(TASAS).sort()[0]
  return TASAS[antes]
}
function reporte(s, desde, hasta) {
  const ventas = [...s.ventas.values()].filter((v) => v.fecha >= desde && v.fecha <= hasta).map((v) => ({ ...v, usd: v.total_cop / tasa(v.fecha) }))
  const agrupar = (k) => Object.entries(Object.groupBy(ventas, (v) => v[k])).map(([nombre, vs]) => ({ [k]: nombre, total_usd: +vs.reduce((n, v) => n + v.usd, 0).toFixed(2), ventas: vs.length })).sort((a, b) => b.total_usd - a.total_usd)
  const porProducto = Object.groupBy(ventas, (v) => v.sku)
  const mediana = (xs) => { const o = [...xs].sort((a, b) => a - b); return o[Math.floor(o.length / 2)] }
  const atipicos = ventas.filter((v) => { const m = mediana(porProducto[v.sku].map((x) => x.precio)); return porProducto[v.sku].length > 1 && (v.precio > m * 3 || v.precio < m / 3) })
    .map((v) => ({ pedido: v.pedido, sku: v.sku, precio: v.precio, mediana_del_producto: mediana(porProducto[v.sku].map((x) => x.precio)) }))
  return {
    desde, hasta, moneda: 'USD', total_usd: +ventas.reduce((n, v) => n + v.usd, 0).toFixed(2), ventas: ventas.length,
    por_categoria: agrupar('categoria'), por_ciudad: agrupar('ciudad'),
    mas_vendidos: Object.entries(porProducto).map(([sku, vs]) => ({ sku, producto: vs[0].producto, unidades: vs.reduce((n, v) => n + v.cantidad, 0) })).sort((a, b) => b.unidades - a.unidades).slice(0, 3),
    precios_atipicos: atipicos,
  }
}
const resumen = ({ contenido: _c, huella: _h, rechazos, ...c }) => ({ ...c, rechazadas: rechazos.length })
