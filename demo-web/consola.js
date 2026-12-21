// Consola de demostración: el recorrido y los endpoints vienen de escenario.js, que imita al servidor.
import escenario from './escenario.js'

const $ = (s) => document.querySelector(s)
const estado = escenario.iniciar()
if (escenario.metodos) $('#metodo').innerHTML = escenario.metodos.map((m) => `<option>${m}</option>`).join('')
const esc = (t) => String(t).replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c])

document.title = `${escenario.nombre}: demostración`
document.documentElement.style.setProperty('--acento', escenario.color ?? '#7ccbff')
$('#nombre').textContent = escenario.nombre
$('#descripcion').textContent = escenario.descripcion
$('#repo').href = escenario.repo
for (const t of escenario.stack) $('#stack').insertAdjacentHTML('beforeend', `<li>${esc(t)}</li>`)

function pintarJson(v) {
  if (v === undefined || v === '') return '<span class="suave">(sin cuerpo)</span>'
  const texto = typeof v === 'string' ? v : JSON.stringify(v, null, 2)
  return esc(texto).replace(/("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|-?\b\d+(?:\.\d+)?\b/g, (m, s, dos, b) =>
    s ? (dos ? `<span class="k">${s}</span>${dos}` : `<span class="s">${s}</span>`) : b ? `<span class="b">${m}</span>` : `<span class="n">${m}</span>`)
}

function cargar(p) {
  $('#metodo').value = p.metodo
  $('#ruta').value = typeof p.ruta === 'function' ? p.ruta(estado) : p.ruta
  const cab = typeof p.cabeceras === 'function' ? p.cabeceras(estado) : (p.cabeceras ?? escenario.cabeceras?.(estado) ?? {})
  $('#cabeceras').value = Object.keys(cab).length ? JSON.stringify(cab) : ''
  const cuerpo = typeof p.cuerpo === 'function' ? p.cuerpo(estado) : p.cuerpo
  $('#cuerpo').value = cuerpo === undefined ? '' : JSON.stringify(cuerpo, null, 2)
}

async function enviar() {
  const boton = $('.enviar')
  let cabeceras = {}, cuerpo
  try {
    cabeceras = $('#cabeceras').value.trim() ? JSON.parse($('#cabeceras').value) : {}
    cuerpo = $('#cuerpo').value.trim() ? JSON.parse($('#cuerpo').value) : undefined
  } catch {
    mostrar({ estado: 400, cuerpo: { detail: 'El cuerpo o las cabeceras no son JSON válido' } }, 0)
    return
  }
  boton.disabled = true
  const t0 = performance.now()
  await new Promise((r) => setTimeout(r, 60 + Math.random() * 120)) // como una red rápida
  let r
  try {
    const [ruta, busqueda = ''] = $('#ruta').value.trim().split('?')
    r = await escenario.atender(estado, { metodo: $('#metodo').value, ruta, consulta: new URLSearchParams(busqueda), cabeceras, cuerpo })
  } catch (e) {
    r = { estado: 500, cuerpo: { detail: `Error en la simulación: ${e.message}` } }
  }
  boton.disabled = false
  mostrar(r, performance.now() - t0)
  visual()
  return r
}

function mostrar(r, ms) {
  const e = $('#estado')
  e.textContent = r.estado
  e.className = `estado ${r.estado < 400 ? 'ok' : 'mal'}`
  $('#tiempo').textContent = ms ? `${Math.round(ms)} ms` : ''
  $('#respuesta').innerHTML = pintarJson(r.cuerpo)
}

const visual = () => { $('#visual').innerHTML = escenario.visual(estado) }
estado.alCambiar = visual

escenario.recorrido.forEach((p, i) => {
  const li = document.createElement('li')
  li.innerHTML = `<button type="button"><b>${esc(p.titulo)}</b><small>${esc(p.explica)}</small></button>`
  li.querySelector('button').onclick = async () => {
    cargar(p.peticion)
    const r = await enviar()
    if (r && r.estado < 400) p.despues?.(estado, r)
    li.classList.add('hecho')
    li.nextElementSibling?.querySelector('button').focus()
  }
  $('#recorrido').append(li)
  if (i === 0) cargar(p.peticion)
})
for (const e of escenario.endpoints) {
  const li = document.createElement('li')
  li.innerHTML = `<button type="button" title="${esc(e.resumen)}"><span class="m m-${e.metodo}">${e.metodo}</span>${esc(e.ruta)}</button>`
  li.querySelector('button').onclick = () => { cargar({ ...e, ruta: e.ejemplo?.(estado) ?? e.ruta }); $('#ruta').focus() }
  $('#endpoints').append(li)
}
$('#peticion').onsubmit = (ev) => { ev.preventDefault(); enviar() }
visual()
