/* config.js — pantalla de Configuración. Solo UX: lee/escribe vía la API; el
   backend valida y es la única fuente de verdad (regla 1). */

/* ---- 1a. Cobranza ---- */
async function cargarCobranza() {
  try {
    const cfg = await api("/api/config/cobranza");
    const f = document.getElementById("form-cobranza");
    for (const [k, v] of Object.entries(cfg)) {
      const campo = f.elements[k];
      if (!campo) continue;
      if (campo.type === "checkbox") campo.checked = !!v;
      else campo.value = v;
    }
  } catch (e) { /* sin config aún */ }
}

document.getElementById("form-cobranza").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const datos = {
    fecha_limite_dia: Number(f.fecha_limite_dia.value),
    vitalicio_anios: Number(f.vitalicio_anios.value),
    habilidad_meses_ordinaria: Number(f.habilidad_meses_ordinaria.value),
    habilidad_meses_fraccionamiento: Number(f.habilidad_meses_fraccionamiento.value),
    fracc_inicial_pct: Number(f.fracc_inicial_pct.value),
    fracc_cuota_minima: Number(f.fracc_cuota_minima.value),
    fracc_plazo_max_meses: Number(f.fracc_plazo_max_meses.value),
    permite_pago_parcial: f.permite_pago_parcial.checked,
  };
  const msg = document.getElementById("cobranza-msg");
  try {
    await apiJSON("/api/config/cobranza", "PUT", datos);
    msg.textContent = "Guardado."; msg.className = "msg msg--ok";
  } catch (e) {
    msg.textContent = e.message; msg.className = "msg msg--error";
  }
});

/* ---- 1b. Directorio ---- */
async function cargarMiembros(q = "") {
  const tbody = document.getElementById("dir-tbody");
  tbody.innerHTML = `<tr><td colspan="6">Cargando…</td></tr>`;
  const data = await api("/api/config/miembros?q=" + encodeURIComponent(q));
  if (!data.miembros.length) { tbody.innerHTML = `<tr><td colspan="6">Sin resultados.</td></tr>`; return; }
  tbody.innerHTML = data.miembros.map((m) => `
    <tr><td>${escapar(m.matricula)}</td><td>${escapar(m.dni)}</td>
    <td>${escapar(m.nombre)}</td><td>${escapar(m.email || "")}</td>
    <td>${escapar(m.condicion)}</td><td>${escapar(m.ruc_facturacion || "")}</td></tr>`).join("");
}

document.getElementById("dir-buscar").addEventListener("input", (e) => cargarMiembros(e.target.value));
document.getElementById("dir-nuevo").addEventListener("click", () => abrirModal("modal-miembro"));

document.getElementById("form-miembro").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const datos = {
    matricula: f.matricula.value, dni: f.dni.value,
    nombres: f.nombres.value, apellidos: f.apellidos.value,
    email: f.email.value || null, celular: f.celular.value || null,
    condicion: f.condicion.value, ruc_facturacion: f.ruc_facturacion.value || null,
  };
  try {
    await apiJSON("/api/config/miembros", "POST", datos);
    cerrarModal("modal-miembro"); f.reset(); cargarMiembros();
  } catch (e) { mensajeModal("modal-miembro", e.message); }
});

/* ---- 1c. Conceptos ---- */
async function cargarConceptos(q = "") {
  const tbody = document.getElementById("con-tbody");
  tbody.innerHTML = `<tr><td colspan="5">Cargando…</td></tr>`;
  const data = await api("/api/config/conceptos?q=" + encodeURIComponent(q));
  if (!data.conceptos.length) { tbody.innerHTML = `<tr><td colspan="5">Sin resultados.</td></tr>`; return; }
  const etq = { "10": "10 Gravado", "20": "20 Exonerado", "30": "30 Inafecto" };
  tbody.innerHTML = data.conceptos.map((c) => `
    <tr><td>${escapar(c.nombre)}</td><td>${soles(c.precio)}</td>
    <td>${etq[c.afectacion_igv] || c.afectacion_igv}</td>
    <td>${escapar(c.periodicidad)}</td><td>${c.acepta_pago_parcial ? "Sí" : "No"}</td></tr>`).join("");
}

document.getElementById("con-buscar").addEventListener("input", (e) => cargarConceptos(e.target.value));
document.getElementById("con-nuevo").addEventListener("click", () => abrirModal("modal-concepto"));

document.getElementById("form-concepto").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const datos = {
    nombre: f.nombre.value, precio: Number(f.precio.value),
    afectacion_igv: f.afectacion_igv.value, periodicidad: f.periodicidad.value,
    acepta_pago_parcial: f.acepta_pago_parcial.checked,
  };
  try {
    await apiJSON("/api/config/conceptos", "POST", datos);
    cerrarModal("modal-concepto"); f.reset(); cargarConceptos();
  } catch (e) { mensajeModal("modal-concepto", e.message); }
});

/* ---- Importación CSV (genérica, mismo patrón 1b/1c) ---- */
let importEstado = { base: null, recargar: null };

function abrirImportar(base, titulo, recargar) {
  importEstado = { base, recargar };
  document.getElementById("importar-titulo").textContent = titulo;
  document.getElementById("importar-archivo").value = "";
  document.getElementById("importar-resumen").classList.add("oculto");
  document.getElementById("importar-preview").innerHTML = "";
  document.getElementById("importar-confirmar").disabled = true;
  abrirModal("modal-importar");
}

document.getElementById("dir-importar").addEventListener("click", () =>
  abrirImportar("/api/config/miembros", "Importar " + "miembros", cargarMiembros));
document.getElementById("con-importar").addEventListener("click", () =>
  abrirImportar("/api/config/conceptos", "Importar conceptos", cargarConceptos));

document.getElementById("importar-archivo").addEventListener("change", async (e) => {
  const archivo = e.target.files[0];
  if (!archivo) return;
  const fd = new FormData(); fd.append("archivo", archivo);
  try {
    const r = await api(importEstado.base + "/importar/preview", { method: "POST", body: fd });
    const resumen = document.getElementById("importar-resumen");
    resumen.classList.remove("oculto");
    resumen.innerHTML = `Total: <strong>${r.total}</strong> · Válidas:
      <strong class="msg--ok">${r.validas}</strong> · Errores:
      <strong class="${r.errores ? "msg--error" : ""}">${r.errores}</strong>`;
    let html = "";
    if (r.muestra.length) {
      const cols = Object.keys(r.muestra[0]);
      html += "<table class='tabla'><thead><tr>" + cols.map((c) => `<th>${escapar(c)}</th>`).join("") +
        "</tr></thead><tbody>" + r.muestra.map((fila) =>
          "<tr>" + cols.map((c) => `<td>${escapar(fila[c])}</td>`).join("") + "</tr>").join("") +
        "</tbody></table>";
    }
    if (r.rechazadas.length) {
      html += "<h4>Filas rechazadas</h4><ul class='rechazadas'>" +
        r.rechazadas.map((x) => `<li>Fila ${x.fila}: ${escapar(x.motivo)}</li>`).join("") + "</ul>";
    }
    document.getElementById("importar-preview").innerHTML = html;
    document.getElementById("importar-confirmar").disabled = r.errores > 0 || r.validas === 0;
    mensajeModal("modal-importar", r.errores ? "Corrige los errores antes de confirmar." : "Listo para importar.", r.errores > 0);
  } catch (e) { mensajeModal("modal-importar", e.message); }
});

document.getElementById("importar-confirmar").addEventListener("click", async () => {
  const archivo = document.getElementById("importar-archivo").files[0];
  if (!archivo) return;
  const fd = new FormData(); fd.append("archivo", archivo);
  try {
    const r = await api(importEstado.base + "/importar", { method: "POST", body: fd });
    mensajeModal("modal-importar", `Importadas: ${r.insertadas}.`, false);
    if (importEstado.recargar) importEstado.recargar();
    setTimeout(() => cerrarModal("modal-importar"), 900);
  } catch (e) {
    const cuerpo = e.cuerpo || {};
    if (cuerpo.rechazadas && cuerpo.rechazadas.length) {
      document.getElementById("importar-preview").innerHTML =
        "<h4>Filas rechazadas (no se importó nada)</h4><ul class='rechazadas'>" +
        cuerpo.rechazadas.map((x) => `<li>Fila ${x.fila}: ${escapar(x.motivo)}</li>`).join("") + "</ul>";
    }
    mensajeModal("modal-importar", e.message);
  }
});

/* ---- 1d. Datos de cobro / PagoOK ---- */
async function cargarCobro() {
  try {
    const d = await api("/api/config/cobro");
    const f = document.getElementById("form-cobro");
    ["yape", "plin", "titular", "banco", "cuenta", "cci", "qr_url"].forEach((k) => {
      if (f.elements[k]) f.elements[k].value = d[k] || "";
    });
    document.getElementById("cobro-estado").textContent =
      d.pagook_habilitado ? "PagoOK: configurado" : "PagoOK: no configurado (cola manual)";
    document.getElementById("cobro-estado").className = "msg " + (d.pagook_habilitado ? "msg--ok" : "");
  } catch (e) { /* sin datos aún */ }
}

document.getElementById("form-cobro").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const datos = {
    yape: f.yape.value || null, plin: f.plin.value || null,
    titular: f.titular.value || null, banco: f.banco.value || null,
    cuenta: f.cuenta.value || null, cci: f.cci.value || null,
    qr_url: f.qr_url.value || null,
    ventana_minutos: f.ventana_minutos.value ? Number(f.ventana_minutos.value) : null,
    pagook_base_url: f.pagook_base_url.value || null,
    pagook_api_key: f.pagook_api_key.value || null,
  };
  const msg = document.getElementById("cobro-msg");
  try {
    await apiJSON("/api/config/cobro", "PUT", datos);
    msg.textContent = "Guardado."; msg.className = "msg msg--ok";
    f.pagook_api_key.value = "";
    cargarCobro();
  } catch (e) { msg.textContent = e.message; msg.className = "msg msg--error"; }
});

/* Inicial */
cargarCobranza();
cargarMiembros();
cargarConceptos();
cargarCobro();
