"""Consultas del Congreso (PE) y la Asamblea (EC) que comparten el MCP de
Claude (scripts/mcp_congreso.py) y el chat del cerebro (front/vistas.py).

Todo recibe la conexion (cada uno abre su base: la app la suya, el MCP una
copia fresca de la rama datos), salvo expediente_pe, que va en vivo al API
del Congreso."""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta

from scraper.api import ApiClient, pdf_url, portal_url
from scraper.sync import PER_PAR_ID_ACTUAL


def plano(t: str | None) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(ch) != "Mn")


def extractos(texto: str | None, frase: str, maximo: int, ancho: int = 400) -> list[str]:
    """Hasta `maximo` tramos de `texto` alrededor de `frase` (sin importar tildes ni mayusculas)."""
    t, p, q = texto or "", plano(texto), plano(frase)
    out, i = [], p.find(q) if q else -1
    while i >= 0 and len(out) < maximo:
        out.append("..." + t[max(0, i - ancho):i + len(q) + ancho] + "...")
        i = p.find(q, i + len(q) + ancho)
    return out


def buscar_pl(conn: sqlite3.Connection, pais: str, texto: str, limite: int = 20) -> list[dict]:
    """PL cuyo titulo o sumilla tiene todas las palabras, los mas recientes primero."""
    palabras = plano(texto).split()
    if pais.upper() == "EC":
        sql = ("SELECT n_tramite AS numero, titulo, '' AS sumilla, estado, comision_asignada AS comision, "
               "proponentes_raw AS proponente, fec_presentacion AS fecha, url_portal AS url FROM proyectos "
               "ORDER BY fec_presentacion DESC")
    else:
        sql = ("SELECT pley_num AS numero, cod_tipo_parl AS camara, per_par_id AS periodo, titulo, sumilla, "
               "estado, proponente, grupo_parlamentario AS bancada, fec_presentacion AS fecha, url_portal AS url "
               "FROM proyectos ORDER BY fec_presentacion DESC")
    out = []
    for r in conn.execute(sql):
        if all(p in plano(f"{r['titulo']} {r['sumilla']}") for p in palabras):
            out.append({k: r[k] for k in r.keys() if k != "sumilla" or r[k]})
            if len(out) >= limite:
                break
    return out


def expediente_pe(numero: int, camara: str = "D", periodo: int = PER_PAR_ID_ACTUAL) -> dict:
    """Expediente EN VIVO del API del Congreso. {} si no existe."""
    e = ApiClient(timeout=30, max_retries=2).get_expediente(periodo, numero, camara.upper())
    g = e.get("general")
    if not g:
        return {}
    return {
        "general": {k: g.get(k) for k in ("proyectoLey", "titulo", "sumilla", "fecPresentacion",
                                          "desProponente", "desLegis", "desEstado") if g.get(k)},
        "seguimientos": [{"fecha": (s.get("fecha") or "")[:10], "estado": s.get("desEstado"),
                          "comisiones": s.get("desComisiones"), "detalle": s.get("detalle") or None,
                          "archivos": [{"nombre": a.get("descripcion") or a.get("nombreArchivo"),
                                        "url": pdf_url(a["proyectoArchivoId"])}
                                       for a in s.get("archivos") or [] if a.get("proyectoArchivoId")]}
                         for s in e.get("seguimientos") or []],
        "firmantes": [{"nombre": f.get("nombre"), "bancada": f.get("desGpar"),
                       "rol": "autor" if f.get("tipoFirmanteId") == 1 else "coautor"}
                      for f in e.get("firmantes") or []],
        "acumulados": e.get("acumulados") or [],
        "documentos_comision": [{"comision": ec.get("comisionNombre"), "tipo": sub.get("ecSubseccionNombre"),
                                 "fecha": (a.get("fecha") or "")[:10], "documento": a.get("descripcion")}
                                for ec in e.get("estudioComisiones") or []
                                for sub in ec.get("subsecciones") or [] for a in sub.get("adjuntos") or []],
    }


def proyecto_ec(conn: sqlite3.Connection, numero: str) -> dict:
    p = conn.execute("SELECT * FROM proyectos WHERE n_tramite = ?", (str(numero),)).fetchone()
    if not p:
        return {}
    hist = [dict(r) for r in conn.execute(
        "SELECT changed_at, campo, valor_antes, valor_despues FROM historial_cambios "
        "WHERE n_tramite = ? ORDER BY changed_at DESC", (str(numero),))]
    return {"proyecto": {k: p[k] for k in p.keys() if p[k] not in (None, "")}, "historial": hist}


def sesiones_transcritas(conn: sqlite3.Connection, desde: str, hasta: str | None = None,
                         buscar: str | None = None, maximo: int = 3) -> list[dict]:
    """Sesiones transcritas entre dos fechas AAAA-MM-DD, las mas recientes primero. Con
    `buscar`, solo las que dicen esa frase, con hasta `maximo` extractos cada una."""
    filas = conn.execute(
        "SELECT video_id, tipo, titulo, fecha, duracion_seg, texto, fetched_at FROM sesiones_transcripciones "
        "WHERE fecha BETWEEN ? AND ? AND tipo NOT LIKE 'Entrevista:%' ORDER BY fecha DESC, tipo",
        (desde, hasta or desde)).fetchall()
    out = []
    for r in filas:
        item = {"video_id": r["video_id"], "tipo": r["tipo"], "titulo": r["titulo"], "fecha": r["fecha"],
                "minutos": round((r["duracion_seg"] or 0) / 60), "caracteres": len(r["texto"] or ""),
                "actualizado": r["fetched_at"]}
        if buscar:
            ext = extractos(r["texto"], buscar, maximo)
            if not ext:
                continue
            item["extractos"] = ext
        out.append(item)
    return out


def transcripcion(conn: sqlite3.Connection, video_id: str, buscar: str | None = None,
                  desde_caracter: int = 0, largo: int = 20000) -> dict:
    r = conn.execute("SELECT titulo, fecha, texto FROM sesiones_transcripciones WHERE video_id = ?",
                     (video_id,)).fetchone()
    if not r:
        return {}
    texto = r["texto"] or ""
    base = {"titulo": r["titulo"], "fecha": r["fecha"], "caracteres": len(texto)}
    if buscar:
        return {**base, "extractos": extractos(texto, buscar, 10)}
    fin = desde_caracter + largo
    return {**base, "texto": texto[desde_caracter:fin], "siguiente": fin if fin < len(texto) else None}


# ------------------------------------------------------------------ chat del cerebro
# El chat hace una sola llamada al modelo: lo que hay que consultar se decide aca por reglas.
_NUM_PL = re.compile(r"(?:\bpl\b|proyectos? de ley|\bproyecto\b|tr[aá]mite|expediente)\s*(?:n[°º.o]*\s*)?0*(\d{1,5})\b", re.I)
_AGENDA = re.compile(r"agenda|convocad|qu[eé] (?:hay|se ve|ven|toca)|sesiones? de (?:hoy|ma[nñ]ana)", re.I)
_DICHO = re.compile(r"dijo|dijeron|se habl[oó]|mencion|debat|declar|respondi|plante[oó]|transcrip", re.I)
# fuera del tema al buscar en lo transcrito (son de la pregunta, no de lo que se dijo)
_RUIDO = set("pleno comision comisiones sesion sesiones congreso asamblea camara senado diputados debate debatio "
             "dijo dijeron mencionaron menciono hablo hablaron declaro respondio planteo transcripcion".split())


def _numero_pl(m: re.Match, pregunta: str, pais: str | None, conn_ec) -> dict | None:
    n = int(m[1])
    if pais == "EC":
        p = proyecto_ec(conn_ec, str(n)) if conn_ec else {}
        if not p:
            return None
        d = p["proyecto"]
        hist = "; ".join(f"{(h['changed_at'] or '')[:10]} {h['campo']}: {h['valor_despues']}" for h in p["historial"][:6])
        return {"clave": f"vivo_pl_EC_{n}", "tipo": "pl", "pais": "EC", "fecha": (d.get("last_changed_at") or "")[:10],
                "titulo": f"Trámite {n}: {d.get('titulo', '')}", "url": d.get("url_portal"), "largo": 1500,
                "texto": f"Estado según el portal de la Asamblea: {d.get('estado')}. Comisión: {d.get('comision_asignada') or '-'}. "
                         f"Proponentes: {d.get('proponentes_raw') or '-'}. Cambios: {hist or 'sin registro'}."}
    camaras = ["S", "D"] if re.search(r"senado", pregunta, re.I) else ["D", "S"]
    for cam in camaras:
        try:
            e = expediente_pe(n, cam)
        except Exception as ex:  # API caido: el chat sigue con lo del cerebro
            print(f"[congreso] expediente {n}{cam}: {ex}")
            return None
        if e:
            g, segs = e["general"], e["seguimientos"]
            autor = next((f for f in e["firmantes"] if f["rol"] == "autor"), None)
            hist = "; ".join(f"{s['fecha']} {s['estado']}{' (' + s['comisiones'] + ')' if s['comisiones'] else ''}"
                             for s in segs[:6])
            return {"clave": f"vivo_pl_PE_{n}_{cam}", "tipo": "pl", "pais": "PE",
                    "fecha": segs[0]["fecha"] if segs else g.get("fecPresentacion"),
                    "titulo": f"PL {g.get('proyectoLey')}: {g.get('titulo', '')}",
                    "url": portal_url(PER_PAR_ID_ACTUAL, n, cam),
                    "largo": 1500,
                    "texto": f"Datos en vivo del Congreso. Cámara: {'Senado' if cam == 'S' else 'Diputados'}. "
                             f"Presentado el {g.get('fecPresentacion')}. Último movimiento el {segs[0]['fecha'] if segs else '-'}. "
                             f"Autor: {autor['nombre'] + ' (' + (autor['bancada'] or '-') + ')' if autor else '-'}. "
                             f"Sumilla: {g.get('sumilla', '')}. Historial (más reciente primero): {hist}."}
    return None


def docs_en_vivo(pregunta: str, plan: dict, conn_pe, conn_ec, hoy: date | None = None) -> list[dict]:
    """Documentos que el cerebro no tiene al dia, en el formato del chat ({clave, tipo, pais,
    fecha, titulo, url, texto, largo}): expediente en vivo si nombra un PL, agenda si pregunta
    que hay, y extractos de lo transcrito si pregunta que se dijo."""
    from core.legislativo import PAISES
    hoy = hoy or date.today()
    pais = plan.get("pais")
    out: list[dict] = []
    for m in _NUM_PL.finditer(pregunta):
        d = _numero_pl(m, pregunta, pais, conn_ec)
        if d:
            out.append(d)
    if _AGENDA.search(pregunta):
        dias = 1 if re.search(r"ma[nñ]ana", pregunta, re.I) else 0
        hasta = hoy + timedelta(days=7 if re.search(r"semana", pregunta, re.I) else dias)
        for p, c in (("PE", conn_pe), ("EC", conn_ec)):
            if c is None or (pais and pais != p):
                continue
            try:
                for a in PAISES[p]["agendas"](c, hoy + timedelta(days=dias), hasta)[:5]:
                    out.append({"clave": f"vivo_agenda_{a['clave']}", "tipo": "sesion", "pais": p, "fecha": a["fecha"],
                                "titulo": f"Agenda: {a['nombre']} {a.get('hora') or ''}".strip(), "url": None,
                                "largo": 1200, "texto": a["texto"]})
            except Exception as ex:
                print(f"[congreso] agenda {p}: {ex}")
    if _DICHO.search(pregunta) and conn_pe is not None:
        from cerebro.tarjetas import consulta
        palabras = [w for w in plano(consulta(pregunta)[0]).split() if len(w) >= 4 and w not in _RUIDO]
        if palabras:
            desde = (hoy - timedelta(days=(plan.get("dias") or 8) - 1)).isoformat()
            frase = " ".join(palabras)
            ses = sesiones_transcritas(conn_pe, desde, hoy.isoformat(), frase)
            if not ses and len(palabras) > 1:  # la frase entera no aparece: la palabra mas larga
                ses = sesiones_transcritas(conn_pe, desde, hoy.isoformat(), max(palabras, key=len))
            for s in ses[:3]:
                if pais and s["tipo"].endswith("(EC)") != (pais == "EC"):
                    continue
                out.append({"clave": f"vivo_tx_{s['video_id']}", "tipo": "sesion",
                            "pais": "EC" if s["tipo"].endswith("(EC)") else "PE", "fecha": s["fecha"],
                            "titulo": f"Transcripción: {s['tipo']} · {s['titulo']}",
                            "url": f"https://www.facebook.com/watch/?v={s['video_id'][3:]}" if s["video_id"].startswith("fb_")
                            else f"https://www.youtube.com/watch?v={s['video_id']}",
                            "largo": 2500, "texto": " ".join(s["extractos"])})
    return out


if __name__ == "__main__":
    assert extractos("Hola ÁRBOL grande", "arbol", 1, ancho=2) == ["...a ÁRBOL g..."]
    assert _NUM_PL.search("¿en qué va el PL 00498?")[1] == "498"
    assert _NUM_PL.search("estado del proyecto de ley 780 en Diputados")[1] == "780"
    assert not _NUM_PL.search("qué proyectos hay sobre biometría")
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE sesiones_transcripciones (video_id, tipo, titulo, fecha, duracion_seg, texto, fetched_at)")
    c.execute("INSERT INTO sesiones_transcripciones VALUES ('v1', 'Pleno: Asamblea Nacional (EC)', 'S142', "
              "'2026-12-15', 60, 'el proyecto de Alivio Financiero por El Niño', '')")
    docs = docs_en_vivo("¿Qué se dijo en el Pleno sobre la ley de alivio financiero?", {"pais": None, "dias": None},
                        c, None, hoy=date(2026, 12, 16))
    assert len(docs) == 1 and "Alivio Financiero" in docs[0]["texto"] and docs[0]["pais"] == "EC", docs
    print("ok")
