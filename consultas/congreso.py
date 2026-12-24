"""Consultas del Congreso (PE) y la Asamblea (EC) que comparten el MCP de
Claude (scripts/mcp_congreso.py) y el chat del cerebro (front/vistas.py).

Todo recibe la conexion (cada uno abre su base: la app la suya, el MCP una
copia fresca de la rama datos), salvo expediente_pe, que va en vivo al API
del Congreso."""
from __future__ import annotations

import html
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import quote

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
    docs = [dict(r) for r in conn.execute(
        "SELECT fase, descripcion AS archivo, url, captured_at FROM documentos WHERE n_tramite = ? ORDER BY orden",
        (str(numero),))]
    grupo = [dict(r) for r in conn.execute(
        "SELECT DISTINCT p.n_tramite AS numero, p.titulo FROM unificacion_pl a "
        "JOIN unificacion_pl b ON b.grupo_id = a.grupo_id JOIN proyectos p ON p.n_tramite = b.n_tramite "
        "WHERE a.n_tramite = ? AND b.n_tramite <> a.n_tramite", (str(numero),))]
    return {"proyecto": {k: p[k] for k in p.keys() if p[k] not in (None, "")}, "historial": hist,
            "documentos": docs, "unificado_con": grupo}


_API_EC = "https://leyes.asambleanacional.gob.ec/apiconsulta/api"


def expediente_ec(numero: str) -> list[dict]:
    """Expediente EN VIVO del API publico del portal de la Asamblea (los sistemas 1.0 y 2.0).
    Un tramite puede traer varios proyectos (el original y el unificado). [] si no existe."""
    import requests

    def pedir(ruta: str, **params):
        r = requests.get(f"{_API_EC}/{ruta}", params=params, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        return r.json() or []

    out = []
    for p in pedir("getProjectsByFilter", parPresentationDateFrom="1979-01-01",
                   parPresentationDateTo=f"{date.today().year + 1}-12-31", parProcedure=numero, parDescription="",
                   parFase="Todas", parCommission=0, parProposer="", parUnified="false"):
        if str(p.get("procedure")) != str(numero):
            continue
        if p["system"] == "PPLESS_1":
            docs = [{"fase": d.get("estado"), "archivo": d["nombreArchivo"],
                     "url": "https://publico.asambleanacional.gob.ec/alfresco/d/d/workspace/SpacesStore/"
                            f"{d['url']}/{quote(d['nombreArchivo'])}"}
                    for d in pedir("getFilesListPpless1", parProcessInstanceId=p["idTracking"])]
        else:
            docs = [{"fase": d.get("phaseName"), "tipo": d.get("documentType"),
                     "fecha": (d.get("filePresentationDate") or "")[:10], "archivo": d["fileName"],
                     "url": "https://proyectosdeley.asambleanacional.gob.ec/fileservice/file/download?fileName="
                            f"{quote(d['fileName'])}&system=ppless&subDirectory={d['url'].strip('/').split('/', 1)[-1]}"}
                    for d in pedir("getFilesListPpless2", parIdProject=p["idProject"])]
        out.append({"numero": str(numero), "titulo": p.get("description"), "fase": p.get("phaseName"), "comision": p.get("meetingGroupName"),
                    "proponente": p.get("proposer"), "fecha": (p.get("datePresentation") or "")[:10],
                    "retirado": bool(p.get("retired")), "documentos": docs})
    return out


# --------------------------------------------- noticias y sesiones de un tramite (EC)
_ASAMBLEA_EC = ("Portal de la Asamblea Nacional", "Agenda de la Asamblea Nacional", "X - Asamblea Nacional",
                "X - Mishel Mancheno (Pdta. Asamblea)")
# palabras de cualquier titulo de ley: no distinguen un proyecto de otro
_GENERICAS = set("proyecto proyectos organica organico reformatoria reformatorio reforma reformas codigo ecuador "
                 "ecuatoriano ecuatoriana republica nacional para sobre entre desde general libro integral derecho "
                 "derechos proteccion fortalecer fortalecimiento garantizar regular establecer personas mediante "
                 "ley leyes".split())


def url_video(video_id: str) -> str:
    return (f"https://www.facebook.com/watch/?v={video_id[3:]}" if video_id.startswith("fb_")
            else f"https://www.youtube.com/watch?v={video_id}")


def _sin_html(t: str | None) -> str:
    # el resumen viene cortado a 500: puede terminar a mitad de una etiqueta
    return " ".join(html.unescape(re.sub(r"<[^>]*(?:>|$)", " ", t or "")).split())


def noticias_ec(conn: sqlite3.Connection, texto: str = "", desde: str | None = None, hasta: str | None = None,
                limite: int = 20) -> list[dict]:
    """Noticias de Ecuador sobre la Asamblea (sus boletines y redes, y la prensa que la nombra)
    con todas las palabras de `texto`, las mas recientes primero. `texto` puede ser un tramite."""
    from noticias.avances_ec import _RE_ANCLA_ASAMBLEA
    palabras, vistas, out = plano(texto).split(), set(), []
    for r in conn.execute(
            "SELECT n.titulo, n.resumen, COALESCE(n.fecha_pub, n.first_seen_at) AS fecha, n.url, f.nombre AS fuente "
            "FROM noticias n JOIN noticias_fuentes f ON f.id = n.fuente_id WHERE f.pais = 'EC' "
            "AND substr(COALESCE(n.fecha_pub, n.first_seen_at), 1, 10) BETWEEN ? AND ? ORDER BY fecha DESC",
            (desde or "0000", hasta or "9999")):
        resumen = _sin_html(r["resumen"])
        todo = f"{r['titulo']} {resumen}"
        llano = plano(todo)
        # el mismo titular llega por el medio y por Google News ("... - El Comercio")
        clave = plano(r["titulo"]).rsplit(" - ", 1)[0].strip()
        if clave in vistas or not all(p in llano for p in palabras):
            continue
        if r["fuente"] not in _ASAMBLEA_EC and not _RE_ANCLA_ASAMBLEA.search(todo):
            continue
        vistas.add(clave)
        out.append({"fecha": r["fecha"], "titulo": r["titulo"], "resumen": resumen[:400], "fuente": r["fuente"],
                    "oficial": r["fuente"] in _ASAMBLEA_EC, "url": r["url"]})
        if len(out) >= limite:
            break
    return out


def _claves(titulo: str) -> list[str]:
    return list(dict.fromkeys(w for w in re.findall(r"[a-zñ]{5,}", plano(titulo)) if w not in _GENERICAS))


def vinculo(texto: str, p: dict) -> dict | None:
    """Relacion de `texto` con el proyecto `p` (numero, titulo, proponente, comision). "seguro" solo
    si nombra el tramite, o si trae el titulo entero y a su proponente. Las reformas a un mismo
    codigo se llaman casi igual, asi que por parecido nunca pasa de "posible"."""
    t = " ".join(plano(texto).split())
    if re.search(rf"\b{re.escape(plano(p['numero']))}\b", t):
        return {"vinculo": "seguro", "por": ["número de trámite"]}
    titulo = " ".join(plano(p["titulo"]).split())
    por, claves = [], _claves(titulo)
    entero = len(titulo.split()) >= 8 and titulo.removeprefix("proyecto de ") in t
    codigo = re.search(r"codigo (?:organico )?(?:de (?:la |el )?)?([a-zñ]{5,})", titulo)
    hay = [c for c in claves if c in t]
    if entero:
        por.append("título completo")
    elif len(claves) >= 2 and len(hay) >= max(2, 0.6 * len(claves)):
        por.append("palabras del título: " + ", ".join(hay[:6]))
    elif codigo and re.search(rf"codigo (?:organico )?(?:de (?:la |el )?)?{codigo[1]}\b", t):
        por.append(f"nombra el código ({codigo[1]})")
    else:
        return None
    nombre = plano(p.get("proponente")).split()  # "APELLIDO APELLIDO NOMBRE NOMBRE"
    autor = len(nombre) >= 3 and nombre[0] in t and any(re.search(rf"\b{re.escape(n)}\b", t) for n in nombre[2:])
    if autor:
        por.append("proponente")
    com = _claves((p.get("comision") or "").replace("No Asignada", ""))
    if com and sum(c in t for c in com) >= min(2, len(com)):
        por.append("comisión")
    return {"vinculo": "seguro" if entero and autor else "posible", "por": por}


def seguimiento_ec(conn_not: sqlite3.Connection, conn_tx: sqlite3.Connection, p: dict, limite: int = 8) -> dict:
    """Noticias y sesiones transcritas ligadas a un proyecto de expediente_ec, y un aviso si son
    posteriores a lo ultimo que muestra el portal. No cambia la fase."""
    from noticias.avances_ec import _RE_TRAMITE
    noticias = []
    for n in noticias_ec(conn_not, desde=p["fecha"], limite=10**6):
        v = vinculo(f"{n['titulo']} {n['resumen']}", p)
        if v:
            noticias.append({**v, **{k: n[k] for k in ("fecha", "titulo", "fuente", "oficial", "url")}})
    noticias.sort(key=lambda n: (n["vinculo"] == "seguro", n["fecha"]), reverse=True)

    sesiones, claves = [], sorted(_claves(p["titulo"]), key=len, reverse=True)
    if claves:
        # LIKE descarta rapido (son 70 MB de texto); "_" en las vocales cubre las tildes
        como = "%" + re.sub(r"[aeioun]", "_", claves[0]) + "%"
        for r in conn_tx.execute(
                "SELECT video_id, tipo, titulo, fecha, texto FROM sesiones_transcripciones WHERE tipo LIKE '%(EC)' "
                "AND fecha >= ? AND texto LIKE ? ORDER BY fecha DESC", (p["fecha"], como)):
            mejor, puntos = None, 0
            for e in extractos(r["texto"], claves[0], 200, ancho=250):
                v = vinculo(e, p)
                if v:
                    puntaje = 10 * (v["vinculo"] == "seguro") + len(v["por"])
                    if puntaje > puntos:
                        mejor, puntos = {**v, "extracto": " ".join(e.split())}, puntaje
            if mejor:
                sesiones.append({**mejor, "fecha": r["fecha"], "sesion": r["tipo"], "titulo": r["titulo"],
                                 "video_id": r["video_id"], "url": url_video(r["video_id"])})
    sesiones.sort(key=lambda s: (s["vinculo"] == "seguro", s["fecha"]), reverse=True)

    ultimo = max([p["fecha"]] + [d.get("fecha") or "" for d in p["documentos"]])
    despues = ([n for n in noticias if n["fecha"][:10] > ultimo and _RE_TRAMITE.search(n["titulo"])]
               + [s for s in sesiones if s["fecha"] > ultimo])
    out = {"ultimo_movimiento_portal": ultimo, "noticias": noticias[:limite], "sesiones": sesiones[:limite],
           "total_noticias": len(noticias), "total_sesiones": len(sesiones)}
    if despues:
        seguro = any(x["vinculo"] == "seguro" for x in despues)
        out["aviso"] = (f"El portal {'está' if seguro else 'puede estar'} atrasado: su último movimiento es del {ultimo} "
                        f"y hay {len(despues)} noticias o sesiones posteriores"
                        f"{'' if seguro else ', con vínculo solo posible'}. La fase mostrada es la del portal; "
                        "confirma la etapa en esas fuentes.")
    return out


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
                            "url": url_video(s["video_id"]),
                            "largo": 2500, "texto": " ".join(s["extractos"])})
    return out


if __name__ == "__main__":
    assert extractos("Hola ÁRBOL grande", "arbol", 1, ancho=2) == ["...a ÁRBOL g..."]
    assert _NUM_PL.search("¿en qué va el PL 00498?")[1] == "498"
    assert _NUM_PL.search("estado del proyecto de ley 780 en Diputados")[1] == "780"
    assert not _NUM_PL.search("qué proyectos hay sobre biometría")
    p = {"numero": "419069", "titulo": "PROYECTO DE LEY ORGÁNICA REFORMATORIA DEL CÓDIGO ORGÁNICO MONETARIO Y FINANCIERO",
         "proponente": "ALAVA MOREIRA MARIA VANESSA", "comision": "Comisión de Régimen Económico y Tributario"}
    assert vinculo("Trámite 419069 pasa al Pleno", p)["vinculo"] == "seguro"
    assert vinculo("Trámite 4190691 pasa al Pleno", p) is None
    assert vinculo("Asamblea aprueba reforma al Código Monetario", p)["vinculo"] == "posible"
    assert vinculo("Ley Orgánica Reformatoria del Código Orgánico Monetario y Financiero", p)["vinculo"] == "posible"
    assert vinculo("Vanessa Álava: Ley Orgánica Reformatoria del Código Orgánico Monetario y Financiero", p)["vinculo"] == "seguro"
    assert vinculo("El Fondo Monetario Internacional visita Quito", p) is None
    assert _sin_html('<a href="x">Hola</a> &amp; <img src="cort') == "Hola &"
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE sesiones_transcripciones (video_id, tipo, titulo, fecha, duracion_seg, texto, fetched_at)")
    c.execute("INSERT INTO sesiones_transcripciones VALUES ('v1', 'Pleno: Asamblea Nacional (EC)', 'S142', "
              "'2026-12-15', 60, 'el proyecto de Alivio Financiero por El Niño', '')")
    docs = docs_en_vivo("¿Qué se dijo en el Pleno sobre la ley de alivio financiero?", {"pais": None, "dias": None},
                        c, None, hoy=date(2026, 12, 16))
    assert len(docs) == 1 and "Alivio Financiero" in docs[0]["texto"] and docs[0]["pais"] == "EC", docs
    print("ok")
