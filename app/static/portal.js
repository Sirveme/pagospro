/* portal.js — portal del miembro (mobile-first). Solo UX: el backend valida y
   calcula el total real desde pagos_detalle (regla 1). Aquí el total es una
   suma de presentación de lo que teclea el miembro. */

let pagoActual = null;  // pago_id de la intención registrada

/* ---- Carga deudas + habilidad ---- */
async function cargarDeudas() {
  const d = await api("/api/portal/deudas");
  document.getElementById("saludo").textContent = "Deudas pendientes — " + d.nombre;
  const hab = document.getElementById("habilidad");
  hab.textContent = d.habilidad_vence
    ? `${d.habilidad_label} vigente hasta: ${d.habilidad_vence}`
    : `${d.habilidad_label}: sin vigencia activa`;
  const tbody = document.getElementById("deudas-tbody");
  if (!d.deudas.length) {
    tbody.innerHTML = `<tr><td colspan="5">No tienes deudas pendientes.</td></tr>`;
    document.getElementById("btn-pagar").disabled = true;
    return;
  }
  tbody.innerHTML = d.deudas.map((x) => `
    <tr data-deuda="${x.id}" data-saldo="${x.saldo}">
      <td>${escapar(x.concepto)}</td><td>${x.anio}</td><td>${x.mes ?? "—"}</td>
      <td>${soles(x.saldo)}</td>
      <td><input class="pagar-hoy" type="number" min="0" max="${x.saldo}" step="0.01"
           inputmode="decimal" value="${x.saldo}"
           ${x.acepta_parcial ? "" : "readonly title='No admite pago parcial'"}></td>
    </tr>`).join("");
  recalcularTotal();
}

/* Suma de presentación (adición de lo tecleado; no es regla de negocio). */
function recalcularTotal() {
  let total = 0;
  $$("#deudas-tbody tr[data-deuda]").forEach((tr) => {
    const v = parseFloat(tr.querySelector(".pagar-hoy").value);
    if (Number.isFinite(v) && v > 0) total = total + v;
  });
  document.getElementById("total-hoy").textContent = soles(total);
}
document.getElementById("deudas-tbody").addEventListener("input", recalcularTotal);

/* ---- Mis pagos ---- */
async function cargarMisPagos() {
  const r = await api("/api/portal/mis-pagos");
  const tbody = document.getElementById("pagos-tbody");
  if (!r.pagos.length) { tbody.innerHTML = `<tr><td colspan="4">Aún no tienes pagos.</td></tr>`; return; }
  tbody.innerHTML = r.pagos.map((p) => `
    <tr><td>${escapar(p.fecha.slice(0, 10))}</td><td>${soles(p.monto)}</td>
    <td>${escapar(p.estado)}</td>
    <td>${p.pdf_url ? `<a href="${escapar(p.pdf_url)}" target="_blank">PDF</a>` : "—"}</td></tr>`).join("");
}

/* ---- Registrar intención + instrucciones ---- */
document.getElementById("btn-pagar").addEventListener("click", async () => {
  const lineas = [];
  $$("#deudas-tbody tr[data-deuda]").forEach((tr) => {
    const v = parseFloat(tr.querySelector(".pagar-hoy").value);
    if (Number.isFinite(v) && v > 0) lineas.push({ deuda_id: Number(tr.dataset.deuda), monto: v });
  });
  if (!lineas.length) { abrirResultado("Atención", "Indica al menos una deuda a pagar."); return; }
  try {
    const r = await apiJSON("/api/portal/intencion", "POST",
      { metodo: document.getElementById("metodo").value, lineas });
    pagoActual = r.pago_id;
    document.getElementById("instr-total").textContent = soles(r.total);
    document.getElementById("instr-datos").innerHTML = construirInstrucciones(r);
    abrirModal("modal-instrucciones");
  } catch (e) { abrirResultado("No se pudo registrar", e.message); }
});

function construirInstrucciones(r) {
  const i = r.instrucciones || {};
  const filas = [];
  if (i.yape) filas.push(`<li><strong>Yape:</strong> ${escapar(i.yape)}</li>`);
  if (i.plin) filas.push(`<li><strong>Plin:</strong> ${escapar(i.plin)}</li>`);
  if (i.titular) filas.push(`<li><strong>Titular:</strong> ${escapar(i.titular)}</li>`);
  if (i.banco) filas.push(`<li><strong>Banco:</strong> ${escapar(i.banco)}</li>`);
  if (i.cuenta) filas.push(`<li><strong>Cuenta:</strong> ${escapar(i.cuenta)}</li>`);
  if (i.cci) filas.push(`<li><strong>CCI:</strong> ${escapar(i.cci)}</li>`);
  let html = filas.length ? `<ul class="datos-cobro">${filas.join("")}</ul>`
    : `<p class="nota">La organización aún no cargó sus datos de cobro. Consulta en caja.</p>`;
  if (i.qr_url) html += `<img class="qr" src="${escapar(i.qr_url)}" alt="QR de cobro">`;
  return html;
}

document.getElementById("btn-tarjeta").addEventListener("click", () => abrirModal("modal-tarjeta"));

/* ---- Comunicar pago ---- */
document.getElementById("btn-comunicar").addEventListener("click", () => {
  cerrarModal("modal-instrucciones");
  document.getElementById("candidatos-zona").classList.add("oculto");
  document.getElementById("manual-zona").classList.add("oculto");
  document.getElementById("candidatos-lista").innerHTML = "";
  document.getElementById("btn-confirmar-pago").disabled = true;
  abrirModal("modal-comunicar");
});

document.getElementById("btn-buscar-pago").addEventListener("click", async () => {
  const hh = Number(document.getElementById("hora-hh").value);
  const mm = Number(document.getElementById("hora-mm").value);
  if (!Number.isInteger(hh) || !Number.isInteger(mm)) {
    mensajeModal("modal-comunicar", "Indica la hora del voucher."); return;
  }
  try {
    const r = await apiJSON("/api/portal/comunicar/candidatos", "POST",
      { pago_id: pagoActual, hora_hh: hh, hora_mm: mm });
    if (r.modo === "pagook" && r.candidatos.length) {
      const lista = document.getElementById("candidatos-lista");
      lista.innerHTML = r.candidatos.map((c, idx) => `
        <label class="candidato">
          <input type="radio" name="cand" value="${escapar(c.match_id)}">
          ${escapar(c.nombre_enmascarado)} ${c.banco ? "· " + escapar(c.banco) : ""}
        </label>`).join("");
      document.getElementById("candidatos-zona").classList.remove("oculto");
      document.getElementById("manual-zona").classList.add("oculto");
      lista.querySelectorAll("input[name=cand]").forEach((ip) =>
        ip.addEventListener("change", () => { document.getElementById("btn-confirmar-pago").disabled = false; }));
      mensajeModal("modal-comunicar", "Selecciona tu pago.", false);
    } else {
      // Guard: sin PagoOK o sin candidatos -> manual.
      document.getElementById("candidatos-zona").classList.add("oculto");
      document.getElementById("manual-zona").classList.remove("oculto");
      document.getElementById("btn-confirmar-pago").disabled = false;
      mensajeModal("modal-comunicar", "Lo validará un cajero.", false);
    }
  } catch (e) { mensajeModal("modal-comunicar", e.message); }
});

document.getElementById("btn-confirmar-pago").addEventListener("click", async () => {
  const hh = Number(document.getElementById("hora-hh").value);
  const mm = Number(document.getElementById("hora-mm").value);
  const sel = document.querySelector("input[name=cand]:checked");
  const datos = {
    pago_id: pagoActual, hora_hh: hh, hora_mm: mm,
    match_id: sel ? sel.value : null,
    origen_digitos: document.getElementById("origen-digitos").value || null,
  };
  try {
    const r = await apiJSON("/api/portal/comunicar/confirmar", "POST", datos);
    cerrarModal("modal-comunicar");
    if (r.estado === "VALIDADO" || r.estado === "COMPROBANTE_EMITIDO") {
      let cuerpo = "<p>¡Pago validado!</p>";
      if (r.pdf_url) cuerpo += `<p><a href="${escapar(r.pdf_url)}" target="_blank">Descargar comprobante (PDF)</a></p>`;
      else if (r.emision_pendiente) cuerpo += "<p class='nota'>Tu comprobante se emitirá en breve.</p>";
      abrirResultado("Pago validado", cuerpo);
    } else {
      abrirResultado("En verificación", `<p>${escapar(r.mensaje)}</p>`);
    }
    cargarDeudas(); cargarMisPagos();
  } catch (e) { mensajeModal("modal-comunicar", e.message); }
});

function abrirResultado(titulo, htmlCuerpo) {
  document.getElementById("res-titulo").textContent = titulo;
  document.getElementById("res-cuerpo").innerHTML = htmlCuerpo;
  abrirModal("modal-resultado");
}

/* Inicial */
cargarDeudas();
cargarMisPagos();
