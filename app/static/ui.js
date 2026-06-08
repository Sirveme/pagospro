/* ui.js — helpers compartidos de UX. SIN lógica de negocio ni cálculo de dinero
   (regla 1): todo cálculo de montos vive en el backend. Aquí solo: fetch,
   modales propios, formateo de presentación y pestañas. */

const $ = (sel, raiz = document) => raiz.querySelector(sel);
const $$ = (sel, raiz = document) => Array.from(raiz.querySelectorAll(sel));

/* Formateo de presentación (NO es cálculo): muestra un número ya calculado por
   el backend con dos decimales. */
function soles(valor) {
  const n = Number(valor);
  return Number.isFinite(n) ? n.toFixed(2) : "0.00";
}

function escapar(texto) {
  const d = document.createElement("div");
  d.textContent = texto == null ? "" : String(texto);
  return d.innerHTML;
}

async function api(url, opciones = {}) {
  const resp = await fetch(url, opciones);
  let cuerpo = null;
  try { cuerpo = await resp.json(); } catch (_) { cuerpo = null; }
  if (!resp.ok) {
    const detalle = (cuerpo && (cuerpo.detail || cuerpo.detalle)) || `Error ${resp.status}`;
    const err = new Error(typeof detalle === "string" ? detalle : "Error de validación");
    err.cuerpo = cuerpo;
    err.status = resp.status;
    throw err;
  }
  return cuerpo;
}

async function apiJSON(url, metodo, datos) {
  return api(url, {
    method: metodo,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(datos),
  });
}

/* Modales propios */
function abrirModal(id) {
  const m = document.getElementById(id);
  if (m) { m.classList.remove("oculto"); const msg = m.querySelector("[data-msg]"); if (msg) msg.textContent = ""; }
}
function cerrarModal(id) {
  const m = document.getElementById(id);
  if (m) m.classList.add("oculto");
}
function mensajeModal(id, texto, esError = true) {
  const m = document.getElementById(id);
  if (!m) return;
  const msg = m.querySelector("[data-msg]");
  if (msg) { msg.textContent = texto; msg.classList.toggle("msg--error", esError); msg.classList.toggle("msg--ok", !esError); }
}

document.addEventListener("click", (e) => {
  if (e.target.matches("[data-cerrar]")) {
    const modal = e.target.closest(".modal");
    if (modal) modal.classList.add("oculto");
  }
  if (e.target.classList.contains("modal")) {
    e.target.classList.add("oculto");
  }
});

/* Pestañas */
function activarTabs(contenedor = document) {
  $$(".tab", contenedor).forEach((tab) => {
    tab.addEventListener("click", () => {
      $$(".tab", contenedor).forEach((t) => t.classList.remove("activa"));
      tab.classList.add("activa");
      const objetivo = tab.dataset.panel;
      $$(".panel", contenedor).forEach((p) => p.classList.toggle("oculto", p.id !== objetivo));
      document.dispatchEvent(new CustomEvent("tab:cambio", { detail: objetivo }));
    });
  });
}

document.addEventListener("DOMContentLoaded", () => activarTabs());
