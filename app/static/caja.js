/* caja.js — pantalla de Caja. Solo UX: el backend valida saldos, pago parcial,
   totales y habilidad (regla 1). Aquí no hay reglas de negocio ni IGV. */

/* ---- 3a. Tablero ---- */
const ETIQUETA_METODO = {
  efectivo: "Efectivo", yape: "Yape", plin: "Plin",
  transferencia: "Transferencia", tarjeta_presencial: "Tarjeta",
};

async function cargarTablero() {
  const r = await api("/api/caja/resumen-dia");
  document.getElementById("kpi-pagado-monto").textContent = soles(r.pagado_monto);
  document.getElementById("kpi-pagado-cant").textContent = r.pagado_cantidad;
  document.getElementById("kpi-val-cant").textContent = r.estado.validados.cantidad;
  document.getElementById("kpi-val-monto").textContent = soles(r.estado.validados.monto);
  document.getElementById("kpi-pv-cant").textContent = r.estado.por_validar.cantidad;
  document.getElementById("kpi-pv-monto").textContent = soles(r.estado.por_validar.monto);
  const cont = document.getElementById("kpi-metodos");
  cont.innerHTML = Object.entries(r.por_metodo).map(([m, v]) => `
    <div class="kpi kpi--mini"><span class="kpi-num">${soles(v.monto)}</span>
    <span class="kpi-lbl">${ETIQUETA_METODO[m] || m} (${v.cantidad})</span></div>`).join("");
}
document.getElementById("tablero-refrescar").addEventListener("click", cargarTablero);

/* ---- 3b. Registrar pago ---- */
let cobrarMiembro = null;

async function buscarMiembro() {
  const q = document.getElementById("reg-buscar").value;
  const tbody = document.getElementById("reg-tbody");
  tbody.innerHTML = `<tr><td colspan="5">Buscando…</td></tr>`;
  const r = await api("/api/caja/buscar-miembro?q=" + encodeURIComponent(q));
  if (!r.miembros.length) { tbody.innerHTML = `<tr><td colspan="5">Sin resultados.</td></tr>`; return; }
  tbody.innerHTML = r.miembros.map((m) => `
    <tr><td>${escapar(m.matricula)}</td><td>${escapar(m.nombre)}</td>
    <td>${m.deudas_pendientes}</td><td>${soles(m.saldo_total)}</td>
    <td><button class="boton boton--mini" data-cobrar="${m.id}" data-nombre="${escapar(m.nombre)}">Cobrar</button></td></tr>`).join("");
}
document.getElementById("reg-buscar-btn").addEventListener("click", buscarMiembro);
document.getElementById("reg-buscar").addEventListener("keydown", (e) => { if (e.key === "Enter") buscarMiembro(); });

document.getElementById("reg-tbody").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-cobrar]");
  if (!btn) return;
  cobrarMiembro = Number(btn.dataset.cobrar);
  document.getElementById("cobrar-nombre").textContent = btn.dataset.nombre;
  const r = await api("/api/caja/deudas/" + cobrarMiembro);
  const tbody = document.getElementById("cobrar-tbody");
  tbody.innerHTML = r.deudas.map((d) => `
    <tr data-deuda="${d.id}" data-saldo="${d.saldo}" data-parcial="${d.acepta_parcial ? 1 : 0}">
      <td>${escapar(d.concepto)}</td><td>${escapar(d.periodo)}</td>
      <td>${soles(d.saldo)}</td>
      <td><input type="number" class="pagar-hoy" min="0" max="${d.saldo}" step="0.01"
           value="${d.saldo}" ${d.acepta_parcial ? "" : "readonly title='Este concepto no admite pago parcial'"}></td>
    </tr>`).join("");
  if (!r.deudas.length) tbody.innerHTML = `<tr><td colspan="4">Sin deudas pendientes.</td></tr>`;
  recalcularTotalVista();
  abrirModal("modal-cobrar");
});

/* Suma de presentación de las cifras que el cajero escribe (adición simple, no
   es una regla de negocio). El total autoritativo lo recalcula el backend. */
function recalcularTotalVista() {
  let total = 0;
  $$("#cobrar-tbody tr[data-deuda]").forEach((tr) => {
    const inp = tr.querySelector(".pagar-hoy");
    const v = parseFloat(inp.value);
    if (Number.isFinite(v) && v > 0) total = total + v;
  });
  document.getElementById("cobrar-total").textContent = soles(total);
}
document.getElementById("cobrar-tbody").addEventListener("input", recalcularTotalVista);

document.getElementById("cobrar-confirmar").addEventListener("click", async () => {
  const lineas = [];
  $$("#cobrar-tbody tr[data-deuda]").forEach((tr) => {
    const v = parseFloat(tr.querySelector(".pagar-hoy").value);
    if (Number.isFinite(v) && v > 0) lineas.push({ deuda_id: Number(tr.dataset.deuda), monto: v });
  });
  if (!lineas.length) { mensajeModal("modal-cobrar", "Indica al menos una línea a cobrar."); return; }
  const datos = {
    miembro_id: cobrarMiembro,
    metodo: document.getElementById("cobrar-metodo").value,
    operacion_codigo: document.getElementById("cobrar-operacion").value || null,
    lineas,
  };
  try {
    const r = await apiJSON("/api/caja/cobrar", "POST", datos);
    let txt = `Cobro registrado (${r.estado}). `;
    if (r.emitido && r.pdf_url) txt += `Comprobante emitido: ${r.pdf_url}`;
    else if (r.emision_pendiente) txt += `Emisión pendiente: ${r.motivo || ""}`;
    mensajeModal("modal-cobrar", txt, false);
    cargarTablero();
    setTimeout(() => { cerrarModal("modal-cobrar"); buscarMiembro(); }, 1400);
  } catch (e) { mensajeModal("modal-cobrar", e.message); }
});

/* ---- 3c. Validar ---- */
let rechazoPagoId = null;

async function cargarPorValidar() {
  const tbody = document.getElementById("validar-tbody");
  tbody.innerHTML = `<tr><td colspan="5">Cargando…</td></tr>`;
  const r = await api("/api/caja/por-validar");
  if (!r.pagos.length) { tbody.innerHTML = `<tr><td colspan="5">No hay pagos por validar.</td></tr>`; return; }
  tbody.innerHTML = r.pagos.map((p) => `
    <tr><td>${escapar(p.miembro)}</td><td>${soles(p.monto)}</td>
    <td>${ETIQUETA_METODO[p.metodo] || p.metodo}</td>
    <td>${p.evidencia_hora ? "🕒 " + escapar(p.evidencia_hora.slice(11, 16)) + " · " : ""}${escapar(p.operacion_codigo || "—")}</td>
    <td>
      <button class="boton boton--mini" data-aprobar="${p.pago_id}">Aprobar</button>
      <button class="boton boton--mini boton--peligro" data-rechazar="${p.pago_id}">Rechazar</button>
    </td></tr>`).join("");
}
document.getElementById("validar-refrescar").addEventListener("click", cargarPorValidar);

document.getElementById("validar-tbody").addEventListener("click", async (e) => {
  const ap = e.target.closest("[data-aprobar]");
  const re = e.target.closest("[data-rechazar]");
  if (ap) {
    try {
      await apiJSON("/api/caja/validar-pago", "POST", { pago_id: Number(ap.dataset.aprobar), accion: "aprobar" });
      cargarPorValidar(); cargarTablero();
    } catch (err) { alertaInline(err.message); }
  }
  if (re) { rechazoPagoId = Number(re.dataset.rechazar); document.getElementById("rechazo-motivo").value = ""; abrirModal("modal-rechazo"); }
});

document.getElementById("rechazo-confirmar").addEventListener("click", async () => {
  const motivo = document.getElementById("rechazo-motivo").value.trim();
  if (!motivo) { mensajeModal("modal-rechazo", "El motivo es obligatorio."); return; }
  try {
    await apiJSON("/api/caja/validar-pago", "POST", { pago_id: rechazoPagoId, accion: "rechazar", motivo });
    cerrarModal("modal-rechazo"); cargarPorValidar(); cargarTablero();
  } catch (e) { mensajeModal("modal-rechazo", e.message); }
});

function alertaInline(texto) {
  const tbody = document.getElementById("validar-tbody");
  const tr = document.createElement("tr");
  tr.innerHTML = `<td colspan="5" class="msg--error">${escapar(texto)}</td>`;
  tbody.prepend(tr);
}

/* ---- 3d. Consultar ---- */
async function consultarPagos() {
  const p = new URLSearchParams();
  const d = document.getElementById("con-desde").value; if (d) p.set("fecha_desde", d);
  const h = document.getElementById("con-hasta").value; if (h) p.set("fecha_hasta", h);
  const q = document.getElementById("con-q").value; if (q) p.set("q", q);
  const est = document.getElementById("con-estado").value; if (est) p.set("estado", est);
  const met = document.getElementById("con-metodo").value; if (met) p.set("metodo", met);
  const tbody = document.getElementById("con-tbody");
  tbody.innerHTML = `<tr><td colspan="6">Buscando…</td></tr>`;
  const r = await api("/api/caja/pagos?" + p.toString());
  if (!r.pagos.length) { tbody.innerHTML = `<tr><td colspan="6">Sin resultados.</td></tr>`; return; }
  tbody.innerHTML = r.pagos.map((x) => `
    <tr><td>${escapar(x.fecha.slice(0, 10))}</td><td>${escapar(x.miembro)}</td>
    <td>${soles(x.monto)}</td><td>${ETIQUETA_METODO[x.metodo] || x.metodo}</td>
    <td>${escapar(x.estado)}${x.emision_pendiente ? " <span class='etq etq--warn'>emisión pend.</span>" : ""}</td>
    <td><button class="boton boton--mini" data-detalle="${x.pago_id}">Ver</button></td></tr>`).join("");
}
document.getElementById("con-buscar-btn").addEventListener("click", consultarPagos);

document.getElementById("con-tbody").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-detalle]");
  if (!btn) return;
  const r = await api("/api/caja/pago/" + btn.dataset.detalle);
  let html = `<p><strong>${escapar(r.miembro)}</strong> — ${escapar(r.fecha.slice(0, 16).replace("T", " "))}</p>
    <p>Estado: <strong>${escapar(r.estado)}</strong> · Método: ${ETIQUETA_METODO[r.metodo] || r.metodo}
    · Total: S/ ${soles(r.monto)}</p>`;
  if (r.motivo_rechazo) html += `<p class="msg--error">Motivo rechazo: ${escapar(r.motivo_rechazo)}</p>`;
  html += "<table class='tabla'><thead><tr><th>Concepto</th><th>Periodo</th><th>Aplicado S/</th></tr></thead><tbody>" +
    r.lineas.map((l) => `<tr><td>${escapar(l.concepto)}</td><td>${escapar(l.periodo)}</td><td>${soles(l.monto_aplicado)}</td></tr>`).join("") +
    "</tbody></table>";
  if (r.comprobante) {
    html += `<p>Comprobante: ${escapar(r.comprobante.tipo)} ${escapar(r.comprobante.serie_numero || "")}
      — ${escapar(r.comprobante.estado_sunat || "")}`;
    if (r.comprobante.pdf_url) html += ` · <a href="${escapar(r.comprobante.pdf_url)}" target="_blank">PDF</a>`;
    html += "</p>";
  }
  if (r.emision_pendiente) {
    html += `<p class="msg--error">Emisión pendiente.
      <button class="boton boton--mini" id="btn-reintentar" data-pago="${r.pago_id}">Reintentar emisión</button></p>`;
  }
  document.getElementById("detalle-cuerpo").innerHTML = html;
  abrirModal("modal-detalle");
});

document.getElementById("detalle-cuerpo").addEventListener("click", async (e) => {
  const btn = e.target.closest("#btn-reintentar");
  if (!btn) return;
  try {
    const r = await api("/api/caja/reintentar-emision/" + btn.dataset.pago, { method: "POST" });
    btn.outerHTML = r.emitido ? "Emitido." : `Sigue pendiente: ${escapar(r.motivo || "")}`;
    cargarTablero();
  } catch (err) { btn.outerHTML = escapar(err.message); }
});

/* Carga perezosa por pestaña */
document.addEventListener("tab:cambio", (e) => {
  if (e.detail === "panel-tablero") cargarTablero();
  if (e.detail === "panel-validar") cargarPorValidar();
});

/* Inicial */
cargarTablero();
