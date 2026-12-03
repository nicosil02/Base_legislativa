// Redactar alertas, Buscar en todo y Resumen para clientes.
const negrita = (t) => esc(t).replace(/\*([^*\n]+?)\*/g, "<b>$1</b>");

VISTAS.alertas = (() => {
  // El chat vive en el navegador: seguir pidiendo ajustes no depende del servidor.
  // Se guarda en el navegador (localStorage): salir de la seccion, recargar o abrir otra alerta no borra nada.
  const CLAVE = "vali:redaccion";
  const guardado = (() => { try { return JSON.parse(localStorage.getItem(CLAVE) || "{}"); } catch { return {}; } })();
  const c = { cliente: "", historia: [], material: null, borrador: null, final: null, entrada: "", ...guardado.c, ocupado: false };
  let recientes = guardado.recientes ?? [];
  let raiz;
  const persistir = () => {
    const { ocupado, ...resto } = c;
    try { localStorage.setItem(CLAVE, JSON.stringify({ c: resto, recientes })); } catch { /* lleno: se sigue sin guardar */ }
  };
  const tituloDe = (x) => x.material?.items?.[0]?.titulo || (x.historia.find(([r]) => r === "user")?.[1] ?? "").slice(0, 90) || "Sin título";
  // La conversacion actual pasa a "anteriores" antes de empezar otra
  function archivar() {
    if (!c.historia.length) return;
    const { ocupado, ...resto } = c;
    recientes = [{ ...structuredClone(resto), fecha: new Date().toISOString(), titulo: tituloDe(c) }, ...recientes].slice(0, 10);
  }
  function anteriores() {
    const caja = raiz.querySelector(".r-ant");
    caja.innerHTML = recientes.length ? `<details><summary>Conversaciones anteriores (${recientes.length})</summary>
      ${recientes.map((r, i) => `<div class="suger"><div><b>${esc(App.nombre(r.cliente))}</b> ${esc(oracion(r.titulo))}<small>${esc(fechaCorta(r.fecha))}</small></div>
        <button type="button" class="btn" data-retomar="${i}">Retomar</button><button type="button" class="btn" data-borrar="${i}">Borrar</button></div>`).join("")}</details>` : "";
    caja.onclick = (e) => {
      const ret = e.target.closest("[data-retomar]"), bor = e.target.closest("[data-borrar]");
      if (ret) {
        const r = recientes[ret.dataset.retomar];
        recientes = recientes.filter((x) => x !== r);
        archivar();
        Object.assign(c, { cliente: r.cliente, historia: r.historia, material: r.material, borrador: r.borrador, final: r.final ?? null, entrada: r.entrada ?? "" });
        App.ir("alertas");  // repinta con el cliente de esa conversacion
      }
      if (bor) { recientes.splice(Number(bor.dataset.borrar), 1); persistir(); anteriores(); }
    };
  }
  const FALLO = "No se pudo conectar con Gemini: ";
  const validos = () => c.historia.filter(([r, t]) => r === "user" || !t.startsWith(FALLO));
  const respuestas = () => validos().filter(([r]) => r === "assistant");
  // el modelo bueno es gemini-3.6-flash; sin cupo pasa a lite o gemma y escribe peor
  const MODELO = { "gemini-3.5-flash-lite": "Flash-Lite", "gemma-4-26b-a4b-it": "Gemma" };
  const flojo = (m) => MODELO[m[2]] ? ` · ${MODELO[m[2]]}` : "";

  function mensajes() {
    const caja = raiz.querySelector(".chat");
    // el primer mensaje con material es el prompt interno, no algo que se escribio
    // el texto completo de cada version esta a la derecha; aca va recortado y con su numero
    let n = 0;
    const ultima = respuestas().at(-1);
    caja.innerHTML = c.historia.slice(c.material?.items?.length && !c.borrador ? 1 : 0).map((m) => {
      const [r, t] = m;
      if (r === "user") return `<div class="msg user">${negrita(t).replace(/\n/g, "<br>")}</div>`;
      if (t.startsWith(FALLO)) return `<div class="msg assistant">${esc(t)}</div>`;
      n += 1;
      return `<button type="button" class="msg assistant version${m === ultima ? " actual" : ""}" data-v="${n}">
        <b>Versión ${n}${m === ultima ? ", a la derecha" : ""}${flojo(m)}</b><span>${esc(t.replace(/\*/g, "").replace(/\s*\n+\s*/g, " · "))}</span></button>`;
    }).join("") + (c.ocupado ? `<div class="msg assistant pensando">${esc(c.ocupado)}</div>` : "");
    caja.onclick = (e) => {  // volver a una version anterior: pasa a la derecha para editarla
      const v = e.target.closest("[data-v]");
      if (!v) return;
      c.final = respuestas()[v.dataset.v - 1][1];
      persistir(); guardar();
      App.aviso(`Versión ${v.dataset.v} a la derecha`);
    };
    const ult = caja.lastElementChild;
    if (ult && !quieto()) ult.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: 200, easing: "cubic-bezier(.23,1,.32,1)" });
    App.$(".main").scrollTop = App.$(".main").scrollHeight;
    persistir();
    guardar();
  }

  function guardar() {
    const caja = raiz.querySelector(".final");
    const ult = respuestas().at(-1);
    raiz.querySelector(".r-nueva").hidden = !c.historia.length;
    if (!ult) {
      caja.innerHTML = `<h2>La alerta</h2><div class="vacio">Aquí aparece la alerta cuando Gemini la redacte. A la izquierda conversas con él para ajustarla.</div>`;
      return;
    }
    const p = c.material?.items?.[0] ?? {};
    caja.innerHTML = `<div class="f-cab"><h2>La alerta</h2><span class="nota">${(i => i < 0 ? "Con tus cambios" : `Versión ${i + 1}`)(respuestas().findLastIndex(([, t]) => t === (c.final ?? ult[1])))}</span>
        <button type="button" class="btn g-revisar" title="Gemini la revisa contra la fuente: qué cambia, vigencia, relación con el cliente, relleno y datos sin fuente. Gasta un pedido.">Revisar</button><button type="button" class="btn g-editar">Editar</button><button type="button" class="btn pri g-copiar">Copiar</button></div>
      ${(m => MODELO[m?.[2]] ? `<div class="aviso">La escribió ${MODELO[m[2]]} porque se acabó el cupo de Gemini Flash. Escribe peor, revísala con más cuidado.</div>` : "")(respuestas().find(([, t]) => t === (c.final ?? ult[1])) ?? ult)}
      <div class="previa wa"></div><textarea class="g-texto" rows="14" hidden aria-label="Texto de la alerta">${esc(c.final ?? ult[1])}</textarea>
      <h3 class="f-sub">Guardar en el historial</h3>
      <div class="barra"><input class="buscar g-titulo" placeholder="Título para el historial" aria-label="Título" value="${esc(p.titulo ?? "")}">
        <select class="g-pais" aria-label="País">${["Perú", "Ecuador", "Regional"].map((x) => `<option${x === (PAISES[p.pais] ?? "Perú") ? " selected" : ""}>${x}</option>`).join("")}</select>
        <input class="buscar g-linea" placeholder="Línea, opcional" aria-label="Línea"></div>
      <input class="buscar g-url" placeholder="Fuente" aria-label="Fuente" value="${esc(p.url ?? "")}">
      <div class="linea"><button type="button" class="btn g-guardar">Guardar como enviada a ${esc(App.nombre(c.cliente))}</button></div>`;
    const texto = caja.querySelector(".g-texto");
    const previa = () => { caja.querySelector(".previa").innerHTML = negrita(texto.value); };
    texto.oninput = () => { c.final = texto.value; persistir(); previa(); };
    previa();
    caja.querySelector(".g-editar").onclick = (e) => {
      texto.hidden = !texto.hidden;
      caja.querySelector(".previa").hidden = !texto.hidden;
      e.target.textContent = texto.hidden ? "Editar" : "Ver como queda";
      if (!texto.hidden) texto.focus();
    };
    caja.querySelector(".g-revisar").onclick = () => { if (!c.ocupado) enviar("Revisar contra la fuente", { revisar: true, actual: texto.value }); };
    caja.querySelector(".g-copiar").onclick = async () => { await navigator.clipboard.writeText(texto.value); App.aviso("Texto copiado"); };
    caja.querySelector(".g-guardar").onclick = async (e) => {
      const titulo = caja.querySelector(".g-titulo").value.trim();
      if (!texto.value.trim() || !titulo) return App.aviso("Falta el texto o el título");
      e.target.disabled = true;
      try {
        await App.pedir("guardar_alerta", { cliente: c.cliente, titulo, texto: texto.value, pais: caja.querySelector(".g-pais").value,
                                            url: caja.querySelector(".g-url").value, linea: caja.querySelector(".g-linea").value, borrador: c.borrador });
        c.borrador = null;
        persistir();
        App.aviso(`Guardada en el historial de ${App.nombre(c.cliente)}`);
        borradores();
      } catch (err) { App.fallo(err); }
      e.target.disabled = false;
    };
  }

  function material() {
    const caja = raiz.querySelector(".material");
    const m = c.material;
    caja.innerHTML = m ? m.items.map((it) => `<div class="fila noticia"><div class="marcas">${[it.fuente, it.fecha, it.pais].filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("")}</div><h3>${enlace(it.url, it.titulo) || esc(it.titulo)}</h3></div>`).join("")
      + (m.por_que ? `<p class="nota">Por qué le interesaría: ${esc(m.por_que)}</p>` : "") : "";
  }

  async function borradores() {
    const caja = raiz.querySelector(".borr");
    try {
      const lista = (await App.pedir("borradores")).filter((b) => b.cliente === c.cliente);
      caja.innerHTML = lista.map((b) => `<details><summary>Borrador listo: ${esc(b.titulo)} ${esc(b.fecha ?? "")}</summary><div class="previa">${negrita(b.texto)}</div>
        ${b.sustento ? `<p class="nota">${esc(b.sustento)}</p>` : ""}<div class="linea"><button type="button" class="btn pri" data-usar="${esc(b.id)}">Usar este borrador</button><button type="button" class="btn" data-fuera="${esc(b.id)}">Descartar</button></div></details>`).join("");
      caja.onclick = async (e) => {
        const usar = e.target.closest("[data-usar]"), fuera = e.target.closest("[data-fuera]");
        if (usar) {
          const b = lista.find((x) => x.id === usar.dataset.usar);
          archivar();
          c.material = { cliente: c.cliente, items: [{ titulo: b.titulo, url: b.url, pais: b.pais }] };
          c.historia = [["user", `Borrador preparado para ${c.cliente}. Sustento:\n${b.sustento ?? ""}`], ["assistant", b.texto]];
          c.borrador = b.id;
          c.final = null;
          material(); mensajes(); anteriores();
        }
        if (fuera) { try { await App.pedir("borrador_fuera", { id: fuera.dataset.fuera }); borradores(); } catch (err) { App.fallo(err); } }
      };
    } catch (e) { caja.innerHTML = `<p class="nota">No se pudieron traer los borradores: ${esc(e.message)}</p>`; }
  }

  async function enviar(prompt, extra = {}) {
    c.historia.push(["user", prompt]);
    c.ocupado = extra.revisar ? "Revisando contra la fuente…" : "Redactando…";
    mensajes();
    try {
      const r = await App.pedir("chat", { cliente: c.cliente, historia: validos().slice(0, -1), prompt, ...extra });
      c.historia.push(["assistant", r.respuesta, r.modelo]);
      c.final = null;
    } catch (e) { c.historia.push(["assistant", FALLO + e.message]); }
    persistir();
    c.ocupado = false;
    if (raiz?.isConnected) mensajes();
  }

  async function iniciar(semilla) {
    archivar();
    Object.assign(c, { cliente: semilla.cliente, historia: [], material: semilla, borrador: null, final: null, ocupado: "Buscando contexto y redactando…" });
    anteriores();
    material(); mensajes();
    try {
      const r = await App.pedir("chat_inicio", { cliente: c.cliente, material: semilla });
      c.historia.push(["user", r.prompt], ["assistant", r.error ? `${FALLO}${r.error}. Escribe "sigue" para reintentar.` : r.respuesta, r.modelo]);
    } catch (e) { c.historia.push(["user", ""], ["assistant", FALLO + e.message]); }
    c.ocupado = false;
    persistir();
    if (raiz?.isConnected) mensajes();
  }

  return {
    titulo: "Redactar alertas", sub: "Con el bluebook del cliente y sus alertas anteriores. No envía nada a ningún cliente.",
    async abrir(cuerpo, ctrl) {
      raiz = cuerpo;
      const lista = Object.keys(App.d.clientes);
      const semilla = App.semilla;
      App.semilla = null;
      if (semilla) c.cliente = semilla.cliente;
      c.cliente ||= lista[0];
      ctrl.innerHTML = `<div class="r-cli"></div>`;
      cuerpo.innerHTML = `<div class="redaccion"><section class="r-izq" aria-label="Conversación con Gemini"><h2>Conversación</h2>
        <div class="r-ant"></div><div class="borr"></div><div class="material"></div><div class="chat" aria-live="polite"></div>
        <form class="enviar"><textarea rows="2" aria-label="Mensaje" placeholder="Pega lo que quieras o pide un ajuste. Enter envía."></textarea><button class="btn pri">Enviar</button></form>
        <button type="button" class="btn r-nueva" hidden>Nueva conversación</button></section><aside class="final"></aside></div>`;
      const form = cuerpo.querySelector(".enviar");
      const area = form.querySelector("textarea");
      area.value = c.entrada ?? "";
      area.oninput = () => { c.entrada = area.value; persistir(); };
      form.onsubmit = (e) => { e.preventDefault(); const t = area.value.trim(); if (t && !c.ocupado) { area.value = ""; c.entrada = ""; enviar(t); } };
      area.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } };
      botonesCliente(ctrl.querySelector(".r-cli"), lista, c.cliente, (v) => {
        archivar();
        Object.assign(c, { cliente: v, historia: [], material: null, borrador: null, final: null });
        material(); mensajes(); borradores(); anteriores();
      }, false);
      cuerpo.querySelector(".r-nueva").onclick = () => { archivar(); Object.assign(c, { historia: [], material: null, borrador: null, final: null }); material(); mensajes(); anteriores(); };
      anteriores();
      if (semilla) iniciar(semilla); else { material(); mensajes(); }
      borradores();
    },
  };
})();

VISTAS.buscar = (() => {
  const ETIQUETA = { pl: "Proyecto de ley", noticia: "Noticia", sesion: "Sesión", alerta: "Alerta enviada" };
  const VER = { pl: "Abrir el proyecto", noticia: "Leer la noticia", sesion: "Ver la sesión", alerta: "Ver la alerta" };
  const ICO = { pl: "doc", noticia: "diario", sesion: "micro", alerta: "pluma" };
  const EJEMPLOS = [
    ["micro", "Comisiones", "¿Qué pasó esta semana en las comisiones con temas de identidad digital?"],
    ["doc", "Proyectos", "¿Qué proyectos sobre agroquímicos avanzaron en Perú y Ecuador?"],
    ["persona", "Autoridades", "¿Qué dijeron los ministros sobre inteligencia artificial?"]];
  // Lo que hace el cerebro mientras responde (tarda 30 a 90 s): se ve avanzar en vez de un "Pensando" fijo
  const PASOS = ["Buscando en proyectos de ley", "Revisando transcripciones de sesiones", "Leyendo noticias y normas",
    "Cruzando lo encontrado", "Escribiendo la respuesta"];
  const CHECK = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7"/></svg>';
  const FLECHA = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M5.5 11.5 12 5l6.5 6.5"/></svg>';
  const avatar = '<span class="cz-av logo" aria-hidden="true"></span>';

  function pasos(ol) {
    let i = 0;
    const sumar = () => {
      const previo = ol.querySelector(".activo");
      if (previo) { previo.classList.replace("activo", "hecho"); previo.querySelector(".cz-ic").innerHTML = CHECK; }
      ol.insertAdjacentHTML("beforeend", `<li class="activo"><span class="cz-ic"></span>${esc(PASOS[i])}</li>`);
      entrar([ol.lastElementChild]);
      i += 1;
    };
    sumar();
    const reloj = setInterval(() => { if (i < PASOS.length) sumar(); else clearInterval(reloj); }, 7000);
    return () => clearInterval(reloj);
  }

  // La frase de arriba aparece letra a letra (rapido; quieta si el sistema pide menos movimiento)
  function escribir(el, texto) {
    if (quieto() || texto.length > 600) { el.innerHTML = negrita(texto); return Promise.resolve(); }
    el.classList.add("escribiendo");
    return new Promise((listo) => {
      let n = 0;
      const paso = Math.max(2, Math.round(texto.length / 90));
      const t = setInterval(() => {
        n = Math.min(texto.length, n + paso);
        el.textContent = texto.slice(0, n);
        if (n >= texto.length) { clearInterval(t); el.innerHTML = negrita(texto); el.classList.remove("escribiendo"); listo(); }
      }, 16);
    });
  }

  const tarjeta = (t) => {
    const tipo = t.doc?.tipo ?? "";
    return `<article class="cz-tar t-${esc(tipo || "nada")}">
      <div class="cz-tcab"><span class="cz-tic">${icono(ICO[tipo] ?? "estrella", 16)}</span>${t.etiqueta ? `<span class="cz-etq">${esc(t.etiqueta)}</span>` : ""}</div>
      <h3>${esc(t.titulo)}</h3>
      <dl>${t.puntos.map((p) => `<div>${p.clave ? `<dt>${esc(p.clave)}</dt>` : ""}<dd>${negrita(p.texto)}</dd></div>`).join("")}</dl>
      ${t.doc ? `<a class="cz-ver" href="${web(t.doc.url)}" target="_blank" rel="noopener"><span><b>${esc(VER[tipo] ?? "Abrir la fuente")}</b><small>${esc(t.doc.titulo)}${t.doc.fecha ? ` · ${esc(fechaCorta(t.doc.fecha))}` : ""}</small></span>${icono("fuera", 15)}</a>`
        : `<p class="cz-sin">${t.fuente ? `Según ${esc(t.fuente)}` : "Sin documento enlazado"}</p>`}
    </article>`;
  };

  async function pintarRespuesta(caja, r) {
    // el servidor recien desplegado puede seguir con el codigo viejo un rato: ese devolvia texto suelto
    if (typeof r === "string") r = { intro: r, tarjetas: [], relacionados: [] };
    r = r ?? {};
    const rel = r.relacionados ?? [];
    const tipos = unicos(rel.map((x) => x.tipo));
    caja.innerHTML = `${rel.length ? `<p class="cz-fuentes"><span class="cz-pila">${tipos.map((x) => `<span class="t-${esc(x)}">${icono(ICO[x] ?? "doc", 12)}</span>`).join("")}</span>
        Consultó ${plural(rel.length, "documento relacionado", "documentos relacionados")}</p>` : ""}
      <p class="cz-intro"></p><div class="cz-tars"></div>`;
    await escribir(caja.querySelector(".cz-intro"), r.intro || (r.tarjetas?.length ? "" : "El cerebro no encontró una respuesta para esto. Prueba con otras palabras o con un tema más concreto."));
    const tars = caja.querySelector(".cz-tars");
    tars.innerHTML = (r.tarjetas ?? []).map(tarjeta).join("");
    if (rel.length) tars.insertAdjacentHTML("afterend", `<details class="cz-rel"><summary>Ver los ${rel.length} documentos relacionados</summary><ul>${rel.map((x) =>
      `<li><span class="cz-mini t-${esc(x.tipo)}">${icono(ICO[x.tipo] ?? "doc", 12)}</span>${enlace(x.url, x.titulo || "Sin título")}<small>${esc(PAISES[x.pais] ?? x.pais)}${x.fecha ? ` · ${esc(fechaCorta(x.fecha))}` : ""}</small></li>`).join("")}</ul></details>`);
    entrar(tars.children);
  }

  return {
    titulo: "Buscar en todo", sub: "Pregúntale al cerebro o busca documentos de Perú y Ecuador.",
    async abrir(cuerpo) {
      const f = App.f("buscar", { q: "", pais: "", tipo_doc: "", k: "15" });
      cuerpo.innerHTML = `<section class="cz">
          <header class="cz-cab">${avatar}<div><h2>Cerebro Vali</h2><p>Cruza proyectos, sesiones y noticias, y enlaza cada dato a su fuente. Sabe hasta ayer.</p></div><span class="cz-cuenta"></span></header>
          <div class="cz-hilo" aria-live="polite">
            <div class="cz-vacio"><p class="cz-hola">¿Qué quieres saber?</p>
              <div class="cz-sug">${EJEMPLOS.map(([ic, t, q]) => `<button type="button" class="cz-s" data-q="${esc(q)}"><span class="cz-sic">${icono(ic, 16)}</span><small>${esc(t)}</small><span>${esc(q)}</span></button>`).join("")}</div></div>
          </div>
          <form class="cz-comp"><textarea rows="1" aria-label="Pregunta" placeholder="Pregunta lo que quieras, por ejemplo qué se dijo sobre agroquímicos esta semana"></textarea>
            <button class="cz-env" aria-label="Preguntar">${FLECHA}</button></form>
        </section>
        <h2 class="b-tit">O busca documentos</h2>
        <form class="barra filtros b-form">${campoFiltro({ k: "q", t: "Ej.: regulación de plaguicidas, biometría, PL 565 (tecla /)", tipo: "texto" }, f)}
        ${campoFiltro({ k: "pais", t: "País", todos: "Ambos países", ops: Object.entries(PAISES) }, f)}
        ${campoFiltro({ k: "tipo_doc", t: "Tipo", todos: "Todo tipo", ops: Object.entries({ pl: "Proyectos de ley", noticia: "Noticias", sesion: "Sesiones", alerta: "Alertas enviadas" }) }, f)}
        <select data-f="k" aria-label="Resultados">${["15", "30", "60"].map((n) => `<option${n === f.k ? " selected" : ""}>${n}</option>`).join("")}</select>
        <button class="btn pri">Buscar</button></form>
        <div class="b-res"></div>`;
      escucharFiltros(cuerpo.querySelector(".b-form"), f, () => App.recordar("buscar"));
      App.pedir("total_cerebro").then((n) => { const c = cuerpo.querySelector(".cz-cuenta"); if (c && n != null) c.textContent = `${miles(n)} documentos`; }).catch(() => {});
      const res = cuerpo.querySelector(".b-res");
      cuerpo.querySelector(".b-form").onsubmit = async (e) => {
        e.preventDefault();
        if (!f.q?.trim()) return;
        res.innerHTML = espera(4);
        try {
          const filas = await App.pedir("buscar", { q: f.q.trim(), k: f.k, tipo_doc: f.tipo_doc, pais: f.pais });
          res.innerHTML = filas.length ? filas.map((r) => `<article class="fila noticia"><div class="marcas"><span>${esc(ETIQUETA[r.tipo] ?? r.tipo)}</span><span>${esc(r.pais)}</span><span>${esc(fechaCorta(r.fecha) || "sin fecha")}</span></div>
            <h3>${enlace(r.url, r.titulo || "Sin título") || esc(r.titulo || "Sin título")}</h3><small>${esc(r.detalle.join(", "))}</small></article>`).join("") : `<div class="vacio">Sin resultados. Prueba con otra idea.</div>`;
          entrar(res.querySelectorAll(".fila"));
        } catch (err) { res.innerHTML = `<div class="aviso">No se pudo buscar: ${esc(err.message)}</div>`; }
      };
      const hilo = cuerpo.querySelector(".cz-hilo");
      const pf = cuerpo.querySelector(".cz-comp");
      const caja = pf.querySelector("textarea");
      const crecer = () => { caja.style.height = "auto"; caja.style.height = `${Math.min(caja.scrollHeight, 140)}px`; };
      caja.oninput = crecer;
      caja.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); pf.requestSubmit(); } };
      hilo.querySelector(".cz-sug").onclick = (e) => {
        const b = e.target.closest("[data-q]");
        if (b) { caja.value = b.dataset.q; pf.requestSubmit(); }
      };
      pf.onsubmit = async (e) => {
        e.preventDefault();
        const pregunta = caja.value.trim();
        if (!pregunta || pf.dataset.ocupado) return;
        pf.dataset.ocupado = 1;
        pf.classList.add("ocupado");
        caja.value = "";
        crecer();
        hilo.querySelector(".cz-vacio")?.remove();
        hilo.insertAdjacentHTML("beforeend", `<div class="cz-yo">${esc(pregunta)}</div><div class="cz-el">${avatar}<div class="cz-resp"><ol class="cz-pasos"></ol></div></div>`);
        entrar([...hilo.children].slice(-2));
        const resp = hilo.lastElementChild.querySelector(".cz-resp");
        // dentro del hilo y no scrollIntoView: ese movia toda la pagina y la respuesta quedaba fuera de vista
        const verResp = () => hilo.scrollTo({ top: resp.parentElement.offsetTop - hilo.offsetTop - 70, behavior: quieto() ? "auto" : "smooth" });
        verResp();
        const parar = pasos(resp.querySelector(".cz-pasos"));
        try { const r = await App.pedir("preguntar_cerebro", { pregunta }); verResp(); await pintarRespuesta(resp, r); }
        catch (err) { resp.innerHTML = `<div class="aviso">No se pudo responder: ${esc(err.message)}</div>`; }
        finally { parar(); delete pf.dataset.ocupado; pf.classList.remove("ocupado"); }
      };
    },
  };
})();

VISTAS.resumen = (() => {
  let hecho = null;
  const pintar = (caja, r) => {
    caja.innerHTML = r.nota ? `<div class="vacio">${esc(r.nota)}</div>`
      : `<p class="nota">${r.cuenta ? `Armado a las ${esc(r.fecha)} en Lima con ${Object.entries(r.cuenta).map(([k, v]) => `${v} ${esc(k)}`).join(", ")}` : `Último resumen enviado por Telegram, ${esc(fechaCorta(r.fecha))}`}</p>
         <div class="resumen">${negrita(r.texto.replace(/\*\*/g, "*")).replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')}</div>`;
  };
  return {
    titulo: "Resumen para clientes", sub: "Lo de las últimas 24 horas que le importa a cada cliente, con el porqué y el enlace",
    async abrir(cuerpo, ctrl) {
      ctrl.innerHTML = `<button type="button" class="btn pri r-armar">Armar ahora con lo último</button>`;
      cuerpo.innerHTML = `<div class="r-caja">${espera(3)}</div>`;
      const caja = cuerpo.querySelector(".r-caja");
      const boton = ctrl.querySelector(".r-armar");
      boton.onclick = async () => {
        boton.disabled = true;
        caja.innerHTML = `<div class="msg assistant pensando">Juntando lo de las últimas 24 horas y escribiendo el resumen, puede tardar 1 minuto.</div>`;
        try { hecho = await App.pedir("resumen_nuevo"); pintar(caja, hecho); } catch (e) { caja.innerHTML = `<div class="aviso">No se pudo armar el resumen: ${esc(e.message)}</div>`; }
        boton.disabled = false;
      };
      pintar(caja, hecho ?? await App.pedir("resumen"));
    },
  };
})();
