"""Datos y acciones de la interfaz propia (front/*.js).

Un hilo arma cada seccion por detras y la guarda en memoria: leer los PDF, las
matrices y cruzar con el cerebro tarda, y nadie debe esperarlo. El navegador
pide una seccion con `atender()`, la filtra alla y solo vuelve aqui para lo que
escribe algo o necesita calcularse (transcripciones, chat, busqueda).
"""
from __future__ import annotations

import datetime as dt
import html
import importlib
import json
import math
import re
import sqlite3
import threading
import sys
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from alerts import historial
from alerts import que_paso_hoy as q
from alerts.chat import REVISION, contexto_relacionado, mensaje_inicial, responder
from cerebro.ui import afinidad_claves, afinidad_noticias, afinidad_tema_noticias, conexion, historias_noticias, le_interesa
from consultas import agenda_ec, agenda_pe, camara_pe, ecuador, hora_a_minutos, matriz_pls, peru
from core import legislativo, store
from core.db import connect_ro, db_path
from noticias import pagina
from noticias.feedback_store import deshacer_descarte, list_descartadas, registrar_combinadas, registrar_descarte
from noticias.temas import clasificar, pais_por_contenido, todos_los_temas
from scraper.categorias import CATEGORIA_CLIENTES_PL
from scraper.sync import FECHA_INICIO_BICAMERAL

MAX_ATRASO_H = 6  # los datos se refrescan varias veces al dia: mas que esto es que se trabaron
DIAS_AGENDA = 7
CADA_SEG = 300
TIPOS = {"norma": "Norma", "pl": "Proyecto", "noticia": "Noticia"}
DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
BORRADORES = "data/alertas_borradores.json"
VENTANA_NOTICIAS = "date('now', '-7 days')"
MAX_NOTICIAS = 6000  # ponytail: alcanza para la semana completa hoy; si crece, bajar a 3 dias o paginar
LARGO_RESUMEN = 400


def _filas(df: pd.DataFrame) -> list[dict]:
    """Sin NaN: JSON.parse no los acepta."""
    return df.astype(object).where(df.notna(), None).to_dict("records")


def _resumen_limpio(resumen: str | None, titulo: str) -> str:
    """Google News manda de resumen un enlace con el mismo titulo: eso no aporta."""
    # algunas fuentes lo mandan escapado (&lt;a href...): decodificar antes de quitar etiquetas
    # y a veces viene cortado a mitad de etiqueta (<a href="... sin cerrar)
    t = html.unescape(re.sub(r"<[a-zA-Z/!][^>]*(>|$)", " ", html.unescape(resumen or "")))
    t = re.sub(r"\s+", " ", t).strip()
    return "" if t[:40].lower() == titulo[:40].lower() else t[:LARGO_RESUMEN]


# Seccion internacional de medios nacionales (Ecuavisa: elecciones de EE. UU.):
# sin ninguna señal de PE/EC y nombrando otro pais, no es coyuntura de aqui.
_EXTRANJERO = re.compile(r"\b(ee\.? ?uu|estados unidos|trump|espa[ñn]a|venezuela|colombia|argentina|chile|"
                         r"m[ée]xico|brasil|bolivia|ir[áa]n|israel|ucrania|rusia|china|europa|gaza)\b", re.I)
# relacion bilateral, lugar o actor local: si es de aqui aunque nombre otro pais
_LOCAL = re.compile(r"\b(lima|quito|guayaquil|cuenca|arequipa|cusco|trujillo|canciller\w*|embajad\w*|congresista\w*|fiscal[ií]a|ministr[oa] de salud)\b", re.I)


def _temas_locales(temas: list, titulo: str, resumen: str) -> list:
    if ("Coyuntura política" in temas and _EXTRANJERO.search(titulo)
            and not _LOCAL.search(f"{titulo} {resumen}")
            and pais_por_contenido(titulo, resumen, "?") is None):
        return [t for t in temas if t != "Coyuntura política"]
    return temas


# ------------------------------------------------------------------ Panel
def _ventanas() -> dict[str, datetime]:
    ahora = q._lima_ahora()
    hoy = ahora.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"Hoy": hoy, "Desde ayer 4 p. m.": hoy - timedelta(hours=8), "Últimos 2 días": ahora - timedelta(days=2)}


def _datos(desde: datetime, pe: sqlite3.Connection, cerebro: sqlite3.Connection | None) -> dict:
    desde_utc = desde.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return {"sin_cerebro": cerebro is None, "noticias": q.hallazgos(pe, cerebro, desde_utc) if cerebro else [],
            "normas": q.normas_datos(pe, desde_utc),
            "pls": q.pls_datos(desde), "sesiones": q.sesiones_datos(pe, desde_utc),
            "entradas": dict(pe.execute(
                """SELECT f.pais, count(*) FROM noticias n JOIN noticias_fuentes f ON f.id = n.fuente_id
                   WHERE n.first_seen_at >= ? GROUP BY 1""", (desde_utc,)).fetchall()),
            "ultimo": pe.execute("SELECT max(first_seen_at) FROM noticias").fetchone()[0]}


def _tramite() -> list[dict]:
    return [{**p, "clientes": q._clientes_de_pl(p["categoria"], p["numero"], p["pais"])}
            for pais in legislativo.PAISES for p in legislativo.tramite(pais)]


def _agenda(cerebro: sqlite3.Connection | None) -> list[dict]:
    hoy = q._lima_ahora().date()
    try:
        puntos = {c: json.loads(p or "[]") for c, p in cerebro.execute("SELECT clave, puntos FROM agenda_avisada")} if cerebro else {}
    except sqlite3.OperationalError:  # agenda_interes aun no corrio en este cerebro.db
        puntos = {}
    filas = [{**a, "puntos": puntos.get(a["clave"], [])}
             for pais in legislativo.PAISES for a in legislativo.agendas(pais, hoy, hoy + timedelta(days=DIAS_AGENDA))]
    return sorted(filas, key=lambda a: (a["fecha"], a["hora"] or ""))


def _dia(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso[:10])
    return f"{DIAS[d.weekday()]} {d.day}/{d.month}"


def _sesion(s: dict) -> str:
    """Ecuador titula "SESION ORDINARIA Nro. 095...": el tipo dice mejor que comision es."""
    if "(EC)" in s["tipo"]:
        titulo = s["tipo"].replace("Comision: ", "Comisión de ").replace("Pleno: ", "Pleno de la ").replace(" (EC)", ", Ecuador")
    else:
        titulo = re.sub(r"^\W*EN VIVO:?\s*", "", s["titulo"]).strip() or "Sesión"
    # los titulos de Peru ya traen la fecha
    return titulo if re.search(r"\d/\d", titulo) or not s["fecha"] else f"{titulo}, {_dia(s['fecha'])}"


def _cuando(a: dict) -> str:
    hora = (a["hora"] or "").replace("AM", " a. m.").replace("PM", " p. m.")
    return ", ".join(x for x in [_dia(a["fecha"]), hora] if x)


def _alertas(datos: dict) -> list[dict]:
    """Todo junto y con la misma forma: normas y proyectos primero, son hechos oficiales."""
    out = [{"tipo": "norma", "titulo": n["titulo"], "url": n["url"], "pais": n["pais"], "fecha": None,
            "porque": {}, "resumen": n["resumen"], "fuente": "Norma publicada", "otras": [], "id": n.get("id"), "tema": None}
           for n in datos["normas"]]
    out += [{"tipo": "pl", "titulo": f"Proyecto {p['numero']}: {p['titulo']}", "url": p["url"], "pais": p["pais"],
             "fecha": p["fecha"], "porque": {c: f"Pasó a {p['valor']}" for c in p["clientes"]},
             "resumen": p["valor"], "fuente": "Proyecto de ley", "otras": [], "id": None, "tema": p["categoria"]}
            for p in datos["pls"] if p["clientes"]]
    out += [{"tipo": "norma" if h["es_norma"] else "noticia", "titulo": h["titulo"], "url": h["url"], "pais": h["pais"], "fecha": h["fecha"],
             "porque": h["clientes"], "resumen": None, "fuente": h["fuente"], "otras": h["otras"], "fuentes": h.get("fuentes", []), "id": h["id"],
             "tema": next(iter(clasificar(h["titulo"], None, h["url"])), None)}
            for h in datos["noticias"] if h["clientes"]]
    for a in out:
        if a["tipo"] == "norma":
            a["titulo"], doc = q.titular_norma(a["titulo"])
            a["fuente"] = doc or a["fuente"]
    # sorted es estable: dentro de cada tipo queda lo mas reciente primero
    return sorted(out, key=lambda a: list(TIPOS).index(a["tipo"]))


def _sesiones(datos: dict) -> list[dict]:
    return [{"tipo": "sesion", "titulo": _sesion(s), "pais": "EC" if "(EC)" in s["tipo"] else "PE", "fecha": s["fecha"],
             "resumen": s["resumen"], "ideas": s["ideas"][:5], "fuente": "Sesión",
             "url": None if s["video_id"].startswith("fb_") else f"https://www.youtube.com/watch?v={s['video_id']}"}
            for s in datos["sesiones"]]


def _proyecto(p: dict) -> dict:
    titulo = re.sub(r"^(PROPOSICIÓN LEGISLATIVA|PROYECTO DE LEY)( ORGÁNICA)? (QUE )?", "", p["titulo"]).capitalize()
    return {"pais": p["pais"], "numero": p["numero"], "titulo": titulo, "etapa": p["etapa"], "clientes": p["clientes"],
            "url": p["url"], "cambio": (p["cambio"] or p["fecha"] or "")[:10]}


def panel() -> dict | None:
    pe = q._ro("proyectos.db")
    if pe is None:
        return None
    cerebro = conexion()
    ventanas = {v: _datos(d, pe, cerebro) for v, d in _ventanas().items()}
    tramite, agenda = _tramite(), _agenda(cerebro)
    datos = next(iter(ventanas.values()))
    alertas = {v: _alertas(d) for v, d in ventanas.items()}
    if cerebro is not None:  # lo ya alertado a un cliente pasa a "Alertadas" con el titulo de la alerta
        from cerebro.embeddings import ya_alertadas
        ya = ya_alertadas({a["id"] for lista in alertas.values() for a in lista if a["id"] is not None}, cerebro)
        for a in (a for lista in alertas.values() for a in lista):
            # una norma no trae clientes de antemano: la marca cualquier alerta que la cuente
            a["ya"] = [c for c in ya.get(a["id"], {}) if c in a["porque"] or a["tipo"] == "norma"]
            for c in a["ya"]:
                a["porque"][c] = f"Ya alertada: {ya[a['id']][c]}"
    atraso =(datetime.now(timezone.utc)
              - datetime.fromisoformat(datos["ultimo"].replace("Z", "+00:00")).astimezone(timezone.utc)).total_seconds() / 3600
    return {
        "ahora": q._lima_ahora().strftime("%d/%m/%Y, %H:%M"), "atrasada": atraso > MAX_ATRASO_H,
        "ultima": f"última noticia hace {atraso:.0f} h" if atraso >= 1 else "última noticia hace menos de 1 h",
        "sin_cerebro": datos["sin_cerebro"], "etapas": legislativo.ETAPAS, "dias_agenda": DIAS_AGENDA,
        "agenda": [{**a, "cuando": _cuando(a)} for a in agenda],
        "proyectos": [_proyecto(p) for p in tramite if p["clientes"]],
        "total_tramite": {p: sum(x["pais"] == p for x in tramite) for p in legislativo.PAISES},
        "ventanas": {v: {"alertas": alertas[v], "sesiones": _sesiones(d), "entradas": d["entradas"]}
                     for v, d in ventanas.items()},
    }


# ------------------------------------------------------------------ Noticias
def noticias(pais: str) -> dict:
    from cerebro.embeddings import AFINIDAD_MEDIA, AFINIDAD_SECTOR, nivel_afinidad
    clientes = historial.clientes(pais)
    df = pagina.load_noticias(pais, VENTANA_NOTICIAS, limit=MAX_NOTICIAS).reset_index(drop=True)
    ids = tuple(int(i) for i in df["ID"])
    # misma regla de load_noticias(cliente=...): "todos" cuenta para cualquiera
    conn = pagina.get_conn()
    de_fuente = {f: t or "" for f, t in conn.execute("SELECT nombre, clientes FROM noticias_fuentes WHERE pais = ?", (pais,))}
    afinidad = {c: afinidad_noticias(ids, c) for c in clientes}
    interesa = le_interesa(ids)
    temas = todos_los_temas()
    sector = {t: afinidad_tema_noticias(ids, t) for t in temas}
    grupos = historias_noticias(ids, tuple(pagina._s(t) for t in df["Título"]), tuple(df["Fuente"])) if len(df) > 1 else [0] * len(df)
    filas = []
    for r, grupo in zip(_filas(df), grupos):
        i = int(r["ID"])
        filas.append({
            "id": i, "titulo": (r["Título"] or "").strip(), "resumen": _resumen_limpio(r["Resumen"], (r["Título"] or "").strip()), "url": r["Enlace"],
            "fecha": (r["Fecha"] or "")[:10], "fuente": r["Fuente"], "cat": r["Categoría fuente"], "temas": _temas_locales(r["Temas"] or [], r["Título"] or "", r["Resumen"] or ""),
            "norma": bool(r["EsNormativa"]), "pl": r["PL_relacionado"] if isinstance(r["PL_relacionado"], str) else None,
            "para": [c for c in clientes if c in de_fuente.get(r["Fuente"], "") or "todos" in de_fuente.get(r["Fuente"], "")], "grupo": int(grupo),
            "af": {c: round(v, 3) for c in clientes if (v := afinidad[c].get(i)) is not None},
            "nivel": {c: nivel_afinidad(afinidad[c].get(i)) for c in clientes if afinidad[c].get(i) is not None},
            "sector": {t: round(v, 3) for t in temas if (v := sector[t].get(i)) is not None and v >= AFINIDAD_SECTOR},
            "interesa": dict(interesa.get(i, [])),
        })
    cortes = {k: conn.execute(f"SELECT {v}").fetchone()[0] for k, v in pagina.VENTANAS.items()}
    salida = {"filas": filas, "kpis": pagina.load_kpis(pais), "clientes": clientes, "temas": temas, "cortes": cortes,
              "categorias": pagina.load_categorias_fuente(pais), "fuentes": pagina.load_fuentes(pais),
              "umbral": AFINIDAD_MEDIA}
    if pais == "EC":
        salida["seguimiento"] = _filas(pagina._seguimiento_pl_ec())
    return salida


def tv(pais: str) -> dict:
    from congreso_live.resumenes_store import list_resumenes
    from noticias.videos import MEDIOS, PEDIDOS_DIR, _norm
    from noticias.tv_monitor import relevante, terminos_de
    from noticias.videos_ui import _RAIZ, _donde, _q

    conn = pagina.get_conn()
    desde = "-14 days"
    videos = _q(conn, """SELECT v.video_id, v.autoridad, v.cargo, v.titulo, v.canal, v.duracion_seg, v.first_seen_at,
                                t.texto IS NOT NULL AS transcrito
                         FROM videos_autoridades v LEFT JOIN sesiones_transcripciones t ON t.video_id = v.video_id
                         WHERE v.pais = ? AND v.first_seen_at >= datetime('now', ?)
                         ORDER BY (t.texto IS NULL), v.first_seen_at DESC, v.duracion_seg DESC""", (pais, desde))
    menciones = _q(conn, """SELECT m.video_id, m.t_seg, m.canal, m.titulo, m.terminos, m.fragmento, m.first_seen_at,
                                   v.texto IS NOT NULL AS transcrito
                            FROM tv_menciones m LEFT JOIN tv_vistos v ON v.video_id = m.video_id
                            WHERE m.pais = ? AND m.first_seen_at >= datetime('now', ?)
                            ORDER BY m.first_seen_at DESC, m.video_id, m.t_seg""", (pais, desde))
    if not videos.empty:
        videos = videos[videos["canal"].map(lambda c: any(m in _norm(c) for m in MEDIOS))]
    if not menciones.empty:
        menciones["terminos"] = menciones["fragmento"].map(lambda f: ", ".join(terminos_de(f)))
        menciones = menciones[menciones["terminos"].map(lambda t: relevante(t.split(", ")) if t else False)]
    resumenes = list_resumenes()
    salida_v = []
    for r in videos.itertuples():
        res = resumenes.get(r.video_id) or {}
        salida_v.append({"video_id": r.video_id, "autoridad": r.autoridad, "titulo": r.titulo, "canal": r.canal or "",
                         "min": int((r.duracion_seg or 0) // 60), "fecha": r.first_seen_at[:10], "transcrito": bool(r.transcrito),
                         "resumen": res.get("resumen"), "ideas": res.get("ideas_clave", []),
                         "pedido": (_RAIZ / PEDIDOS_DIR / f"{r.video_id}.json").exists()})
    salida_m = []
    if not menciones.empty:
        menciones = menciones.head(1000).reset_index(drop=True)
        from noticias.videos_ui import _historias
        menciones["historia"] = _historias(tuple(menciones["fragmento"]))
        for r in menciones.itertuples():
            donde, url = _donde(r)
            salida_m.append({"video_id": r.video_id, "canal": r.canal, "titulo": r.titulo, "terminos": r.terminos,
                             "fragmento": r.fragmento, "fecha": r.first_seen_at[:10], "donde": donde, "url": url,
                             "transcrito": bool(r.transcrito), "historia": int(r.historia)})
    return {"videos": salida_v, "menciones": salida_m}


# ------------------------------------------------------------------ Proyectos de ley
def _clientes_pl(pais: str, claves: list[str], temas: list[str]) -> list[dict]:
    """Misma regla de las paginas viejas: tema del cliente, o su matriz puntual,
    o afinidad alta por significado. {cliente: [nivel, afinidad, en_matriz]}."""
    from cerebro.embeddings import AFINIDAD_ALTA, nivel_afinidad
    matriz = matriz_pls(pais)
    salida: list[dict] = [{} for _ in claves]
    for c in historial.clientes(pais):
        temas_c = set(CATEGORIA_CLIENTES_PL.get(c, []))
        mat = matriz.get(c, set())
        af = afinidad_claves(tuple(f"pl_{pais}_{k}" for k in claves), c)
        for i, (k, tema) in enumerate(zip(claves, temas)):
            a = af.get(f"pl_{pais}_{k}")
            if tema in temas_c or k in mat or (a or 0) >= AFINIDAD_ALTA:
                salida[i][c] = [nivel_afinidad(a), round(a, 3) if a is not None else None, k in mat]
    return salida


def _evolucion(df: pd.DataFrame) -> list[dict]:
    d = df.reset_index()
    return [{"mes": str(r.iloc[0])[:7], "presentados": int(r.iloc[1]), "leyes": int(r.iloc[2])} for _, r in d.iterrows()]


def proyectos_pe() -> dict:
    df = peru.load_proyectos(None, None)
    clientes = _clientes_pl("PE", [str(p) for p in df["PL"]], list(df["Tema"]))
    filas = []
    for r, cli in zip(_filas(df), clientes):
        autores = str(r["Autor(es)"] or "")
        filas.append({"pl": r["PL"], "camara": r["Cámara"], "titulo": r["Título"], "presentado": r["Presentado"],
                      "cambio": r["Último cambio"], "estado": r["Estado"], "autor": autores.split(";")[0].strip(), "autores": autores,
                      "bancada": r["Partido"], "proponente": r["Proponente"], "comision": r["Comisión"],
                      "comisiones": r["_comisiones_all"] if isinstance(r["_comisiones_all"], list) else [], "tema": r["Tema"],
                      "url": r["Portal"], "pdf": r["PDF"], "clientes": cli})
    pls_hoy, noticias_hoy = peru.documentos_hoy()
    cats = peru.load_catalogs()
    estado = peru._sync_status()
    return {"filas": filas, "kpis": {**peru.kpi_totals(), "PLs nuevos hoy": pls_hoy, "Noticias hoy": noticias_hoy},
            "evolucion": _evolucion(peru.evolucion_mensual()), "sugerencias": peru.sugerencias_pendientes(),
            "comisiones": cats.get("comisiones_catalogo", []), "especiales": peru.COMISIONES_ESPECIALES_LABEL,
            "minimo": cats["fec_min"], "maximo": cats["fec_max"], "clientes": historial.clientes("PE"),
            "sync": {"corriendo": estado["running"], "minutos": estado["mins_ago"], "ultimo": estado["last"]}}


def proyectos_ec() -> dict:
    df = ecuador.load_proyectos(None, None)
    claves = [str(t) for t in df["_n_tramite_label"]]
    clientes = _clientes_pl("EC", claves, list(df["Tema"]))
    filas = []
    for r, cli in zip(_filas(df), clientes):
        prop = str(r["Proponentes"] or "")
        filas.append({"pl": str(r["_n_tramite_label"]), "titulo": r["Título"], "presentado": r["Presentado"], "cambio": r["Último cambio"],
                      "estado": r["Estado"], "tipo_prop": r["Tipo proponente"], "proponente": prop.split("/")[0].strip(), "proponentes": prop,
                      "comision": r["Comisión"], "tema": r["Tema"], "unificado": r["Unificado con"],
                      "es_unificado": bool(r["_es_unificado_portal"] or 0) or bool(r["Unificado con"]),
                      "url": str(r["N. Trámite"] or "").split("#")[0], "pdf": r["PDF"], "clientes": cli})
    pls_hoy, noticias_hoy = ecuador.documentos_hoy()
    cats = ecuador.load_catalogs()
    return {"filas": filas, "kpis": {**ecuador.kpi_totals(), "PLs nuevos hoy": pls_hoy, "Noticias hoy": noticias_hoy},
            "evolucion": _evolucion(ecuador.evolucion_mensual()), "candidatas": [dict(c) for c in ecuador._noticias_tramite_recientes()],
            "minimo": cats["fec_min"], "maximo": cats["fec_max"], "clientes": historial.clientes("EC"), "sync": ecuador.last_sync()}


def _detalle_pl_ec(tramite: str) -> dict:
    docs, unif, marcado = ecuador.detalle_pl(tramite)
    grupo = None
    if unif:
        miembros = [m for m in (unif["miembros"] or "").split(",") if m]
        grupo = {"nombre": unif["nombre"], "descripcion": unif["descripcion"], "principal": unif["n_tramite_principal"],
                 "miembros": [{"pl": m["n_tramite"], "titulo": (m["titulo"] or "")[:160], "estado": m["estado"] or "—"}
                              for m in ecuador.proyectos_por_tramite(miembros)]}
    return {"docs": [dict(d) for d in docs], "grupo": grupo, "marcado": bool(marcado)}


# ------------------------------------------------------------------ Agenda
def _transcripciones(df: pd.DataFrame, camara: bool) -> list[dict]:
    from congreso_live.resumenes_store import list_resumenes
    resumenes = list_resumenes()
    salida = []
    for r in _filas(df):
        res = resumenes.get(r["video_id"]) or {}
        salida.append({"video_id": r["video_id"], "tipo": r["tipo"], "titulo": r["titulo"], "fecha": r["fecha"],
                       "dur": r["duracion_seg"], "temas": [t for t in (r.get("temas") or "").split(",") if t],
                       "resumen": res.get("resumen"), "ideas": res.get("ideas_clave", []), "cumplida": res.get("agenda_cumplida"),
                       "extracto": (r["texto"] or "")[:180],
                       "camara": camara_pe._clasificar_camara(r["tipo"], r["titulo"], r["fecha"], r["video_id"], r["texto"]) if camara else None})
    return salida


def agenda_peru() -> dict:
    from alerts.seguimiento_store import list_seguidas
    hoy = dt.date.today()
    fin = hoy + dt.timedelta(days=30)
    cats = agenda_pe.load_catalogs()
    ini = dt.date.fromisoformat(cats["fec_min"] or "2023-08-15")
    df = agenda_pe.load_sesiones(ini, fin)
    ya = frozenset((r["Fecha"], r["Cámara"], camara_pe._tipo_de_comision_oficial(r["Comisión"]), hora_a_minutos(r["Hora"]))
                   for _, r in df[(df["_fuente"] == "comision") & (df["Fecha"] >= FECHA_INICIO_BICAMERAL)].iterrows())
    yt = camara_pe.load_sesiones_youtube(ini, fin, ya)
    if not yt.empty:
        df = pd.concat([df, yt], ignore_index=True)
        df["_h"] = df["Hora"].apply(hora_a_minutos)
        df = df.sort_values(["Fecha", "_h"], ascending=[False, False], kind="mergesort").drop(columns=["_h"])
    kpis = agenda_pe.kpi_totals()
    kpis.pop("Referencias totales", None)
    try:
        seguidas = sorted(list_seguidas())
    except Exception as e:
        print(f"[agenda] seguimiento: {e}")
        seguidas = []
    por_comision = agenda_pe.load_pls_por_comision(ini, fin)
    catalogo = lambda orden: [[n, camara_pe._tipo_de_comision_oficial(n)] for n in orden]
    return {"sesiones": [{"id": int(r["ID"]) if r["ID"] is not None else None, "fuente": r["_fuente"], "fecha": r["Fecha"], "hora": r["Hora"],
                          "comision": r["Comisión"], "camara": r["Cámara"], "tipo": r["Tipo"], "estado": r["Estado"], "nombre": r["Nombre"],
                          "n_pls": int(r["_n_pls"] or 0), "pls": r["PLs en agenda"], "teams": r["_link_teams"], "video": r["_link_video"]}
                         for r in _filas(df)],
            "kpis": kpis, "por_comision": _filas(por_comision), "mesas": _filas(agenda_pe.load_mesas(limit=120)) if agenda_pe.has_mesas_table() else [],
            "transcripciones": _transcripciones(agenda_pe.load_transcripciones(), True),
            "senado": catalogo(camara_pe._SENADO_COMISIONES_ORDEN), "diputados": catalogo(camara_pe._DIPUTADOS_COMISIONES_ORDEN),
            "comisiones": cats["comisiones"], "seguidas": seguidas, "minimo": cats["fec_min"], "clientes": historial.clientes("PE"),
            "temas_cliente": {c: CATEGORIA_CLIENTES_PL.get(c, []) for c in historial.clientes("PE")},
            "matriz": {c: sorted(v) for c, v in matriz_pls("PE").items()}}


def _clave_organo(nombre: str | None) -> str:
    import unicodedata
    t = (nombre or "").split(":", 1)[-1].replace("(EC)", "").strip().lower()
    t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
    return "pleno" if t.startswith("asamblea nacional") else t


def agenda_ecuador() -> dict:
    from congreso_live.facebook_ec import url_video
    hoy = dt.date.today()
    cats = agenda_ec.load_catalogs()
    ini = dt.date.fromisoformat(cats["fec_min"] or "2025-05-01")
    fin = hoy + dt.timedelta(days=30)
    df = agenda_ec.load_sesiones(ini, fin)
    trans = _transcripciones(agenda_ec.load_sesiones_ec_transcritas(), False)
    for t in trans:
        t["url"] = url_video(t["video_id"])
        t["clave"] = f"{_clave_organo(t['tipo'])}|{t['fecha'] or ''}"
    return {"sesiones": [{"uid": r["UID"], "fecha": r["Fecha"], "hora": r["Hora"], "comision": r["Comisión"], "n_pls": int(r["_n_pls"] or 0),
                          "pls": r["PLs en agenda"], "nombre": r["Nombre de sesión"],
                          "clave": f"{_clave_organo(r['Comisión'])}|{r['Fecha'] or ''}"} for r in _filas(df)],
            "kpis": {k: v for k, v in agenda_ec.kpi_totals().items() if k != "Referencias totales"},
            "por_comision": _filas(agenda_ec.load_pls_agenda_ec(ini, fin)), "transcripciones": trans,
            "minimo": cats["fec_min"], "clientes": historial.clientes("EC"),
            "temas_cliente": {c: CATEGORIA_CLIENTES_PL.get(c, []) for c in historial.clientes("EC")},
            "matriz": {c: sorted(v) for c, v in matriz_pls("EC").items()}}


def _organo(tipo: str) -> str:
    """Los tipos vienen sin tildes ("Comision: Gestion Del Estado"): se arreglan los casos que se repiten."""
    t = re.sub(r" (Del|De|La|Y|E) ", lambda m: f" {m[1].lower()} ", tipo.replace(" (EC)", "").strip())
    t = re.sub(r"cion\b", "ción", t)
    for sin, con in (("Politic", "Polític"), ("Economia", "Economía"), ("Energia", "Energía"), ("Gestion ", "Gestión "),
                     ("Inclusion ", "Inclusión "), ("Etica ", "Ética "), (": Mujer", ": la Mujer")):
        t = t.replace(sin, con)
    if t.startswith("Pleno: "):
        x = t[7:]
        return "Pleno de la Asamblea Nacional" if x.startswith("Asamblea") else f"Pleno del {x}" if x in ("Senado", "Congreso") else f"Pleno de {x}"
    if t.startswith("Comision: "):
        x = t[10:]
        return x[0].upper() + x[1:] if x.lower().startswith("mesa") else "Comisión Agraria" if x == "Agrario" else f"Comisión de {x}"
    return t


def transcripciones() -> dict:
    """Todas las sesiones de los dos paises, para la seccion propia. El texto
    completo se pide aparte al abrir una; aqui solo el inicio, que basta para
    el extracto y para saber la camara."""
    from congreso_live.facebook_ec import url_video
    # ponytail: 8000 caracteres alcanzan para la camara; si _camara_del_texto empieza a fallar, subirlo
    df = pd.read_sql_query("""SELECT video_id, tipo, titulo, fecha, duracion_seg, temas, substr(texto, 1, 8000) AS texto
                              FROM sesiones_transcripciones WHERE tipo NOT LIKE 'Entrevista:%'
                              ORDER BY fecha DESC, video_id DESC""", connect_ro("proyectos.db"))
    ec = df["tipo"].str.endswith("(EC)")
    filas = []
    for pais, parte in (("PE", df[~ec]), ("EC", df[ec])):
        for t in _transcripciones(parte, pais == "PE"):
            # los titulos de YouTube conservan "EN VIVO" aunque la sesion ya termino
            filas.append({**t, "pais": pais, "organo": _organo(t["tipo"]),
                          "titulo": re.sub(r"^\W*EN VIVO\s*:?\s*", "", t["titulo"] or "", flags=re.I).strip() or "Sesión",
                          "url": url_video(t["video_id"]) if pais == "EC" else f"https://www.youtube.com/watch?v={t['video_id']}"})
    filas.sort(key=lambda t: (t["fecha"] or "", t["video_id"]), reverse=True)
    return {"filas": filas}


# ------------------------------------------------------------------ Ficha de un proyecto
def _noticias_de_pl(pe: sqlite3.Connection, pais: str, n: int | None, titulo: str) -> list[dict]:
    """Noticias que nombran el PL (Peru, por numero) o lo describen (Ecuador, por palabras)."""
    filas = pe.execute("""SELECT n.id, n.titulo, n.resumen, n.url, COALESCE(n.fecha_pub, n.first_seen_at), f.nombre
                          FROM noticias n JOIN noticias_fuentes f ON f.id = n.fuente_id
                          WHERE f.pais = ? AND n.first_seen_at >= date('now', '-180 days')""", (pais,)).fetchall()
    if n is not None:
        # "PL 709", "proyecto de ley N.° 00709", "proposición legislativa 709/2026"
        pat = re.compile(rf"\b(?:pl|proyecto de ley|proposici[oó]n legislativa)\s*(?:n\.?\s*[°º]\s*)?0*{n}\b", re.I)
        hay = [f for f in filas if pat.search(f"{f[1]} {f[2] or ''}")]
    else:
        from clientes.matrices import coincide_con_noticia
        # Solo el titular: los sumarios del Registro Oficial nombran de todo y empataban con cualquier PL
        # y en minusculas: con titulos en MAYUSCULAS cada palabra contaba como sigla compartida
        hay = [f for f in filas if coincide_con_noticia(titulo.lower(), f[1].lower(), noticia_titulo=f[1].lower())]
    hay.sort(key=lambda f: f[4] or "", reverse=True)
    return [{"id": i, "titulo": t, "url": u, "fecha": (fe or "")[:10], "fuente": fu} for i, t, _r, u, fe, fu in hay[:15]]


def ficha_pl(pais: str, pl: str) -> dict:
    """Todo lo del proyecto en un lugar: tramite, sesiones, votaciones y noticias."""
    pe = connect_ro("proyectos.db")
    if pais == "PE":
        fila = pe.execute("SELECT per_par_id, cod_tipo_parl, pley_num FROM proyectos WHERE proyecto_ley = ?", (pl,)).fetchone()
        if not fila:
            return {"error": "No está en la base"}
        per, tipo, num = fila
        tramite = [{"fecha": (f or "")[:10], "estado": e, "detalle": ", ".join(x for x in (c, d) if x)}
                   for f, e, c, d in pe.execute("""SELECT fecha, estado, comisiones, detalle FROM seguimientos
                       WHERE per_par_id = ? AND cod_tipo_parl = ? AND pley_num = ? ORDER BY fecha DESC""", (per, tipo, num))]
        sesiones = [{"fecha": f, "organo": o, "que": (c or "")[:220]} for f, o, c in pe.execute(
            """SELECT DISTINCT s.fecha, s.nombre_comision, r.contexto FROM sesion_pl_referenciado r
               JOIN sesiones s ON s.id_sesion = r.id_sesion WHERE r.pley_num = ? AND r.per_par_id = ?
               ORDER BY s.fecha DESC LIMIT 20""", (num, per))]
        from consultas.integrantes import integrantes
        from consultas.votaciones import clave_congresista
        por_id = {p["id"]: p for p in integrantes()}
        votos = []
        for vid, cam, f, asunto, si, no, ab, pdf in pe.execute(
                """SELECT id, camara, fecha, asunto, si, no, abst, pdf_url FROM votacion_pleno
                   WHERE pley_num = ? AND pl_cod_tipo_parl = ? ORDER BY fecha DESC""", (num, tipo)):
            nominal = []
            for cong, b, v in pe.execute("SELECT congresista, bancada, voto FROM voto_pleno_nominal WHERE votacion_id = ?", (vid,)):
                p = por_id.get(clave_congresista(cam, cong))
                nominal.append({"id": p["id"] if p else None, "nombre": p["nombre"] if p else cong,
                                "bancada": p["bancada"] if p else (b or "Sin bancada"), "voto": v})
            votos.append({"fecha": f, "asunto": (asunto or "")[:260], "si": si, "no": no, "abst": ab, "url": pdf,
                          "donde": {"senado": "Pleno del Senado", "diputados": "Pleno de Diputados"}.get(cam, "Pleno"),
                          "nominal": nominal})
        from consultas.votos_pe_comisiones import votaciones as de_comisiones
        for v in de_comisiones():
            if v["pl"] == str(int(num)) and (v["camara_pl"] or v["camara"][0].upper()) == tipo:
                votos.append({"fecha": v["fecha"], "asunto": v["asunto"][-260:], "si": v["si"], "no": v["no"], "abst": v["abst"],
                              "url": v["url"], "donde": f"Comisión de {v['comision']}",
                              "nominal": [{"id": i, "nombre": por_id[i]["nombre"] if i in por_id else i, "voto": x,
                                           "bancada": por_id[i]["bancada"] if i in por_id else "Sin bancada"} for i, x in v["votos"].items()]})
        votos.sort(key=lambda x: x["fecha"], reverse=True)
        noticias = _noticias_de_pl(pe, "PE", num, "")
    else:
        ec = connect_ro("proyectos_ec.db")
        fila = ec.execute("SELECT titulo FROM proyectos WHERE n_tramite = ?", (pl,)).fetchone()
        if not fila:
            return {"error": "No está en la base"}
        tramite = [{"fecha": (f or "")[:10], "estado": d, "detalle": f"antes: {a}" if a else ""}
                   for f, a, d in ec.execute("""SELECT changed_at, valor_antes, valor_despues FROM historial_cambios
                       WHERE n_tramite = ? AND campo = 'estado' ORDER BY changed_at DESC""", (pl,))]
        sesiones = [{"fecha": (f or "")[:10], "organo": o, "que": (s or "")[:220]} for f, o, s in ec.execute(
            """SELECT DISTINCT s.fecha, s.nombre_comision, s.summary FROM sesion_ec_pl_referenciado r
               JOIN sesiones_ec s ON s.uid = r.uid WHERE r.n_tramite = ? ORDER BY s.fecha DESC LIMIT 20""", (pl,))]
        votos = _votos_ec_de_pl(ec, pl, fila[0])
        noticias = _noticias_de_pl(pe, "EC", None, fila[0])
    from alerts import pls_seguidos
    return {"tramite": tramite, "sesiones": sesiones, "votos": votos, "noticias": noticias,
            "seguido": pls_seguidos.clave(pais, pl) in pls_seguidos.lista()}


_GENERICAS_EC = {"proyecto", "organica", "organico", "reformatoria", "reformatorio", "reforma", "reformas", "codigo",
                 "varias", "leyes", "sobre", "para", "garantizar", "derecho", "derechos", "nacional", "republica",
                 "ecuador", "ley", "articulo", "articulos", "creacion", "funcionamiento", "desarrollo", "fortalecer",
                 "fortalecimiento", "integral", "sistema", "publico", "publica", "general", "segundo", "primer",
                 "debate", "informe", "aprobar", "texto", "final", "votacion", "mocion", "personas", "entre", "otras"}


def _votos_ec_de_pl(ec, pl: str, titulo: str) -> list[dict]:
    """Votaciones nominales de un PL de Ecuador, en el Pleno (Observatorio) y en comision
    (PDF de la Asamblea), cuyo texto nombra la ley. ponytail: por palabras del titulo; las
    mociones que no nombran la ley ("Que esta Comision...") no entran."""
    from consultas.integrantes import integrantes
    from consultas.votos_ec import votaciones as del_pleno
    from consultas.votos_ec_comisiones import votaciones as de_comisiones
    from core.text import norm
    por_id = {p["id"]: p for p in integrantes() if p["pais"] == "EC"}

    def fila(v: dict, donde: str) -> dict:
        n = {k: 0 for k in ("SI", "NO", "ABST")}
        for x in v["votos"].values():
            n[x] = n.get(x, 0) + 1
        return {"fecha": v["fecha"], "asunto": v["asunto"][:260], "si": n["SI"], "no": n["NO"], "abst": n["ABST"],
                "url": v.get("url"), "donde": donde,
                "nominal": [{"id": i, "nombre": por_id[i]["nombre"] if i in por_id else i.split(":", 1)[-1].title(),
                             "bancada": por_id[i]["bancada"] if i in por_id else "Sin bancada", "voto": x}
                            for i, x in v["votos"].items()]}
    # palabras propias del titulo (sin las que llevan todos: "ley organica reformatoria...")
    propias = {w for w in norm(titulo).split() if len(w) >= 5 and w not in _GENERICAS_EC}
    def nombra(asunto: str) -> bool:
        # lo que va despues de "proyecto": antes suele ir la base legal ("de conformidad con la Ley...")
        _, hay, resto = norm(asunto).partition("proyecto")
        return bool(hay) and len(propias) >= 2 and len(propias & set(resto.split())) >= max(2, math.ceil(0.7 * len(propias)))
    out = [fila(v, "Pleno de la Asamblea") for v in del_pleno() if nombra(v["asunto"])]
    out += [fila(v, v["comision"]) for v in de_comisiones() if nombra(v["asunto"])]
    return sorted(out, key=lambda x: x["fecha"], reverse=True)


def _texto_video(video_id: str) -> str:
    conn = connect_ro("proyectos.db")
    try:  # ordenada por turnos (congreso_live/oradores.py) si ya esta
        f = conn.execute("SELECT turnos FROM sesiones_turnos WHERE video_id = ?", (video_id,)).fetchone()
        if f:
            from congreso_live.oradores import como_texto
            return como_texto(json.loads(f[0]))
    except sqlite3.OperationalError:
        pass
    for tabla in ("sesiones_transcripciones", "tv_vistos"):
        try:
            f = conn.execute(f"SELECT texto FROM {tabla} WHERE video_id = ?", (video_id,)).fetchone()
        except sqlite3.OperationalError:
            continue
        if f and f[0]:
            return f[0]
    return ""


def _vivo_detalle(video_id: str, pais: str) -> dict:
    """Vista en vivo de una sesion. Los puntos salen del estado que vigilar-congreso
    sube a main cada ~15 min; el texto (y de ahi quien habla e instituciones) de la
    base, que la app refresca cada ~30 min."""
    from congreso_live import vista_vivo
    from congreso_live.resumenes_store import list_resumenes
    from consultas.integrantes import integrantes
    estado = store.cargar("data/congreso_live_state.json", {}, ttl=60)
    texto = _texto_video(video_id)
    res = list_resumenes().get(video_id) or {}
    hora = agenda_pe._estado_transcripcion_vivo(video_id) or {}
    return {"puntos": (estado.get("avisado") or {}).get(video_id) or [],
            "resumen": res.get("resumen"), "ideas": res.get("ideas_clave") or [],
            "palabra": vista_vivo.palabra(texto, [p for p in integrantes() if p["pais"] == pais]),
            "entidades": vista_vivo.entidades(texto), "ultimo": vista_vivo.ultimo(texto),
            "segundos": hora.get("duracion_seg"), "hora": hora.get("fetched_at")}


def _vivos() -> list[dict]:
    from congreso_live.detector import vivos_de_interes
    from congreso_live.resumenes_store import list_resumenes
    resumenes = list_resumenes()
    salida = []
    for v in vivos_de_interes():
        estado = agenda_pe._estado_transcripcion_vivo(v["id"])
        salida.append({"pais": v.get("pais") or "PE", "tipo": v["tipo"], "titulo": v["titulo"], "url": v["url"], "id": v["id"],
                       "minutos": int((estado or {}).get("duracion_seg") or 0) // 60 if estado else None,
                       "hora": (estado or {}).get("fetched_at"), "resumen": resumenes.get(v["id"])})
    return salida


# ------------------------------------------------------------------ Alertas, Buscar, Resumen
def _responder(cliente: str, historia: list, prompt: str) -> dict:
    texto, modelo = responder(cliente, historia, prompt)
    return {"respuesta": texto, "modelo": modelo}


def _resumen() -> dict:
    conn = conexion()
    if conn is None:
        return {"nota": "El cerebro todavía no está publicado (lo arma el workflow «Cerebro» en GitHub)."}
    try:
        fila = conn.execute("SELECT fecha, texto FROM resumen_dia ORDER BY fecha DESC LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        fila = None
    return {"fecha": fila[0], "texto": fila[1]} if fila else {"nota": "Todavía no hay resumen guardado. Usa el botón para armar el de hoy."}


def _buscar(a: dict) -> list[dict]:
    from cerebro.embeddings import buscar
    filas = buscar(a["q"], k=int(a["k"]), tipo=a["tipo_doc"] or None, pais=a["pais"] or None, conn=conexion())
    salida = []
    for r in filas:
        extra = json.loads(r["extra"] or "{}")
        salida.append({"tipo": r["tipo"], "pais": r["pais"], "fecha": r["fecha"], "url": r["url"], "titulo": r["titulo"],
                       "detalle": [str(v) for v in (extra.get("fuente"), extra.get("organo"), extra.get("tema"), extra.get("estado")) if v]})
    return salida


def _preguntar_cerebro(pregunta: str) -> dict:
    """{intro, tarjetas, relacionados}: los documentos mas cercanos de todo el
    cerebro van numerados al modelo y cada tarjeta cita su numero (cerebro/tarjetas.py)."""
    from cerebro import tarjetas
    from core import llm
    conn = conexion()
    if conn is None:
        return {"intro": "El cerebro no está disponible en este momento.", "tarjetas": [], "relacionados": []}
    clave = (date.today().isoformat(), " ".join(re.findall(r"\w+", pregunta.lower())))
    if clave in _RESPUESTAS:  # misma pregunta el mismo dia: al instante y sin gastar cupo
        return _RESPUESTAS[clave]
    docs = _docs_cerebro(pregunta, conn)
    intro, ts = tarjetas.leer(llm.generar(tarjetas.prompt(pregunta, docs, date.today().isoformat()), modelo=tarjetas.MODELO_RESPUESTA))
    relacionados = [{k: d.get(k) for k in ("tipo", "pais", "fecha", "url", "titulo")} for d in docs if d.get("url")]
    r = {"intro": intro, "tarjetas": tarjetas.citar(ts, docs), "relacionados": relacionados}
    if r["tarjetas"]:  # una respuesta vacia (cupo, corte) no se guarda: la proxima vez se reintenta
        if len(_RESPUESTAS) > 300:
            _RESPUESTAS.clear()
        _RESPUESTAS[clave] = r
    return r


# ponytail: en memoria del proceso, se pierde al reiniciar la app (pasa a diario); en disco si hiciera falta
_RESPUESTAS: dict[tuple[str, str], dict] = {}


def _docs_cerebro(pregunta: str, conn) -> list[dict]:
    """Los ~18 documentos que lee el modelo, con su texto. La pregunta tal cual no
    encuentra ("agroquímicos" no trae el PL de inocuidad ni "identidad digital" la sesion
    de validacion biometrica, 2/12): se suman busquedas con sinonimos (tarjetas.SINONIMOS), y cada
    una va por significado (vectores) y por raiz de palabra (FTS: "inocui"* "alimen"*)."""
    from cerebro import tarjetas
    from cerebro.embeddings import buscar
    from core import llm
    if tarjetas.MODELO_EXPANDIR is None:  # sinonimos propios: sin llamada al modelo
        p = tarjetas.plan_local(pregunta)
    else:
        try:
            p = tarjetas.plan(llm.generar(tarjetas.EXPANDIR + pregunta, modelo=tarjetas.MODELO_EXPANDIR, json=True), pregunta)
        except Exception as e:
            print(f"[front] expandir pregunta: {e}")
            p = tarjetas.plan_local(pregunta)
    listas = []
    # La pregunta misma siempre va: el modelo no arma las mismas busquedas en cada corrida
    # y una mala tanda perdia el documento (evaluar_chat: 7/9 y despues 6/9 sin cambiar nada).
    for b in [tarjetas.consulta(pregunta)[0], *p["busquedas"]]:
        listas.append(buscar(b, k=40, pais=p["pais"], conn=conn))
        listas.append(_por_raiz(tarjetas.prefijos(b), p["pais"], conn))
    hoy = date.today()
    corte = (hoy - timedelta(days=p["dias"])).isoformat() if p["dias"] else None
    docs = tarjetas.juntar(listas, corte, (hoy - timedelta(days=120)).isoformat(), tipo=p["tipo"])
    textos = _textos_cerebro(docs)
    for d in docs:
        d["texto"] = textos.get(d["clave"], "")
    # lo que el cerebro no tiene al dia (expediente en vivo, agenda, lo dicho en sesion) va
    # primero: es lo mas exacto para la pregunta. El total no pasa de 18 documentos.
    vivos = _docs_en_vivo(pregunta, p)
    return (vivos + docs)[:max(18, len(vivos))]


def _docs_en_vivo(pregunta: str, p: dict) -> list[dict]:
    """consultas/congreso.docs_en_vivo con las bases de la app; [] si algo falla."""
    from consultas.congreso import docs_en_vivo
    pe = ec = None
    try:
        pe, ec = (connect_ro(n) if db_path(n).exists() else None for n in ("proyectos.db", "proyectos_ec.db"))
        return docs_en_vivo(pregunta, p, pe, ec)
    except Exception as e:
        print(f"[front] datos en vivo del Congreso: {e}")
        return []
    finally:
        for c in (pe, ec):
            if c is not None:
                c.close()


def _por_raiz(consulta_fts: str, pais: str | None, conn, k: int = 25) -> list[dict]:
    """Items cuyo titulo tiene todas las raices, los mas pertinentes primero (por fecha, "contratación
    pública" llenaba la lista de cualquier cosa reciente). [] si falla."""
    if not consulta_fts:
        return []
    try:
        # todas las raices; si ninguno las tiene todas, cualquiera (bm25 sube al que tiene mas):
        # "pidieron spdp defensoria biometria" no traia la alerta que dice "solicitan" (3/12)
        for q in (consulta_fts, consulta_fts.replace('* "', '* OR "')):
            filas = [dict(r) for r in conn.execute(
                f"""SELECT i.* FROM items_fts f JOIN items i ON i.id = f.rowid
                    WHERE items_fts MATCH ? {"AND i.pais = ?" if pais else ""}
                    ORDER BY bm25(items_fts, 3.0, 1.0) LIMIT ?""", [q, *([pais] if pais else []), k])]
            if filas:
                return filas
        return []
    except Exception as e:
        print(f"[front] busqueda por raiz: {e}")
        return []


def _textos_cerebro(docs: list[dict]) -> dict[str, str]:
    """clave -> texto para el modelo: la alerta completa (verificada), resumen e ideas
    de la sesion, resumen de la noticia y, para los PL, la etapa ACTUAL de la base de
    proyectos (la del cerebro puede ser vieja)."""
    from congreso_live.resumenes_store import list_resumenes
    out: dict[str, str] = {}
    if any(d["tipo"] == "sesion" for d in docs):
        res = list_resumenes()
        for d in docs:
            if d["tipo"] == "sesion":
                r = res.get(d["clave"].removeprefix("sesion_")) or {}
                out[d["clave"]] = " ".join([r.get("resumen", ""), *r.get("ideas_clave", [])]).strip()
    hist: dict[str, list] = {}  # descifrar el historial una vez por cliente
    for d in docs:
        if d["tipo"] == "alerta":  # clave alerta_<cliente>_<n>, n = posicion en el historial
            slug, _, n = d["clave"].removeprefix("alerta_").rpartition("_")
            try:
                out[d["clave"]] = (hist.get(slug) or hist.setdefault(slug, historial.entradas(slug)))[int(n)]["cuerpo"]
                # el cerebro solo guarda el enlace si la alerta dice "Fuente:"; casi todas lo
                # llevan suelto al final. Sin esto la tarjeta decia "Según bayer: ..." sin enlace.
                enlaces = re.findall(r"https?://[^\s)>\]]+", out[d["clave"]])
                if not d.get("url") and enlaces:
                    d["url"] = enlaces[-1].rstrip(".,;")
            except Exception as e:
                print(f"[front] texto alerta {d['clave']}: {e}")
    ids = [d["clave"].removeprefix("noticia_") for d in docs if d["tipo"] == "noticia"]
    pls = {"PE": [d["clave"].removeprefix("pl_PE_") for d in docs if d["clave"].startswith("pl_PE_")],
           "EC": [d["clave"].removeprefix("pl_EC_") for d in docs if d["clave"].startswith("pl_EC_")]}
    try:
        with connect_ro("proyectos.db") as c:
            if ids:
                for i, resumen in c.execute(f"SELECT id, resumen FROM noticias WHERE id IN ({','.join('?' * len(ids))})", ids):
                    out[f"noticia_{i}"] = resumen or ""
            if pls["PE"]:
                for pl, sumilla, estado, cambio in c.execute(
                        f"SELECT proyecto_ley, sumilla, estado, last_changed_at FROM proyectos WHERE proyecto_ley IN ({','.join('?' * len(pls['PE']))})", pls["PE"]):
                    out[f"pl_PE_{pl}"] = f"Estado actual: {estado or 'sin dato'} (último cambio {(cambio or '')[:10] or 'sin dato'}). {sumilla or ''}"
        if pls["EC"]:
            with connect_ro("proyectos_ec.db") as c:
                for n, estado, comision, cambio in c.execute(
                        f"SELECT n_tramite, estado, comision_asignada, last_changed_at FROM proyectos WHERE n_tramite IN ({','.join('?' * len(pls['EC']))})", pls["EC"]):
                    out[f"pl_EC_{n}"] = f"Estado actual: {estado or 'sin dato'} (último cambio {(cambio or '')[:10] or 'sin dato'}). Comisión: {comision or '-'}"
    except Exception as e:
        print(f"[front] textos del cerebro: {e}")
    for d in docs:
        out.setdefault(d["clave"], d.get("extra") or "")
    return out


def _traer_en_vivo() -> None:
    """Lo que antes frenaba cada pagina con "Sincronizando...": ahora por detras."""
    for nombre, fn in (("pe", peru.fetch_live_pe), ("agenda pe", lambda: agenda_pe.fetch_live_agenda_pe(periodo_leg=dt.date.today().year)),
                       ("agenda ec", agenda_ec.fetch_live_agenda_ec), ("sync", peru.maybe_fire_background_sync)):
        try:
            fn()
        except Exception as e:
            print(f"[front] en vivo {nombre}: {e}")


SECCIONES = {
    "panel": panel, "transcripciones": transcripciones,  # el orden es el de armado al arrancar
    "proyectos_pe": proyectos_pe, "proyectos_ec": proyectos_ec,
    "agenda_pe": agenda_peru, "agenda_ec": agenda_ecuador,
    "noticias_pe": lambda: noticias("PE"), "noticias_ec": lambda: noticias("EC"),
    "tv_pe": lambda: tv("PE"), "tv_ec": lambda: tv("EC"),
}


def _sanar(e: Exception) -> bool:
    """Tras un push, Streamlit Cloud borra los modulos de sys.modules mientras
    otras sesiones importan (ver _importar en app.py). Este hilo vive entre
    recargas y puede quedar con un modulo a medio cargar: "module
    'alerts.que_paso_hoy' has no attribute 'hallazgos'" (3/11/2026) en cada
    vuelta. Se vuelve a importar y se cambia la referencia de este modulo."""
    m = re.match(r"module '([\w.]+)' has no attribute", str(e))
    if not isinstance(e, AttributeError) or not m:
        return False
    viejo = sys.modules.pop(m[1], None)
    nuevo = importlib.import_module(m[1])
    for k, v in list(globals().items()):
        if isinstance(v, types.ModuleType) and (v is viejo or v.__name__ == m[1]):
            globals()[k] = nuevo
    print(f"[front] {m[1]} reimportado tras: {e}")
    return True


def _armar(fn):
    try:
        return fn()
    except AttributeError as e:
        if not _sanar(e):
            raise
        return fn()


def _renovar(almacen: dict) -> None:
    while True:
        # el hilo vive todo el proceso: tras un push, Streamlit recarga el modulo y
        # aqui se toma la version nueva en vez de seguir con las funciones viejas
        m = sys.modules.get(__name__) or importlib.import_module(__name__)
        for nombre, fn in m.SECCIONES.items():
            t0 = time.time()
            try:
                datos = m._armar(fn)
                if datos is not None:
                    almacen[nombre] = {"v": t0, "datos": datos}
            except Exception as e:
                print(f"[front] {nombre}: {type(e).__name__}: {e}")
                almacen.setdefault(nombre, {"error": f"{type(e).__name__}: {e}"})
            print(f"[front] {nombre} {time.time() - t0:.1f}s")
        completo = "panel" in almacen and not almacen["panel"]["datos"]["sin_cerebro"]
        _traer_en_vivo()
        time.sleep(CADA_SEG if completo else 90)  # sin cerebro se reintenta, pero cada vuelta rearma todo


def _vigilar_vivos(almacen: dict) -> None:
    while True:
        try:
            almacen["vivos"] = {"v": time.time(), "datos": _vivos()}
        except Exception as e:
            print(f"[front] vivos: {e}")
        time.sleep(90)


_ARRANQUE = threading.Lock()


def almacen() -> dict:
    """Una por proceso, compartida entre sesiones. Vive en `sys` y no en
    st.cache_resource: tras cada push Streamlit recarga este modulo, el cache
    arrancaba hilos nuevos y los viejos seguian (4/11/2026: varios _renovar
    rearmando todo a la vez, Streamlit Cloud le bajo la CPU a la app)."""
    with _ARRANQUE:
        d = getattr(sys, "_vali_almacen", None)
        if d is None:
            d = sys._vali_almacen = {}
            threading.Thread(target=_renovar, args=(d,), daemon=True, name="vali-renovar").start()
            threading.Thread(target=_vigilar_vivos, args=(d,), daemon=True, name="vali-vivos").start()
    return d


def atender(a: dict, usuario: str | None) -> dict | list | str | None:
    """Una peticion del navegador. Lo que falle vuelve como error y se muestra alla."""
    tipo = a["tipo"]
    if tipo == "seccion":
        hecha = almacen().get(a["nombre"])
        if hecha is None:
            return {"espera": True}
        from alerts import bandeja, pls_seguidos
        return {**hecha, "fuera": sorted(list_descartadas()), "bandeja": bandeja.estados(), "seguidos": sorted(pls_seguidos.lista())}
    if tipo == "texto":
        return _texto_video(a["video_id"])
    if tipo == "vivo_detalle":
        return _vivo_detalle(a["video_id"], a.get("pais") or "PE")
    if tipo == "sesion_pe":
        pls = agenda_pe.load_pls_de_sesion(a["id"], fuente=a["fuente"])
        return {"pls": _filas(pls), "puntos": agenda_pe.load_puntos_agenda(a["id"], fuente=a["fuente"])}
    if tipo == "sesion_ec":
        descripcion, lugar, _f, _h = agenda_ec.load_descripcion(a["uid"])
        return {"descripcion": descripcion, "lugar": lugar, "pls": _filas(agenda_ec.load_pls_de_sesion(a["uid"]).drop(columns=["_score"], errors="ignore"))}
    if tipo == "pl_ec":
        return _detalle_pl_ec(a["pl"])
    if tipo == "pl_en_agendas":
        return _filas(agenda_pe.buscar_pl_en_agendas(int(a["num"])).drop(columns=["_id_sesion", "_raw"]))
    if tipo == "live_pe":
        peru.fetch_live_pe.clear()
        live = peru.fetch_live_pe()
        return {"error_api": live.get("error"), "nuevos": live.get("nuevos") or [], "total_api": live.get("total_api"), "total_db": live.get("total_db")}
    if tipo == "preguntar_sesion":
        from congreso_live.qa_chat import preguntar
        return preguntar(a["pregunta"], _texto_video(a["video_id"]), titulo=a["titulo"])
    if tipo == "descartar":
        registrar_descarte(int(a["id"]), usuario, a.get("titulo"), a.get("clientes"))
        pagina.load_noticias.clear()
    elif tipo == "ficha_pl":
        return ficha_pl(a["pais"], str(a["pl"]))
    elif tipo == "personas":
        from consultas.cargos import cargos
        from consultas.integrantes import integrantes
        from consultas.personas import excongresistas, periodos_previos
        from consultas.votaciones import ORIENTACION_PE, bancadas
        pe = connect_ro("proyectos.db")
        c, previos = cargos(), excongresistas(pe)
        # cuanto se divide y falta cada bancada en el Pleno: va en cada persona para no pedirlo aparte
        div = {(cam, x["bancada"]): x for cam in ("senado", "diputados") for x in bancadas(pe, cam)}
        hojas = Path("data/hojas_vida_pe.json")  # scripts/hojas_vida_jne.py
        hojas = json.loads(hojas.read_text(encoding="utf-8")) if hojas.exists() else {}
        return [{**p, "cargos": c.get(p["id"], []), "orientacion": ORIENTACION_PE.get(p["bancada"]) if p["pais"] == "PE" else None,
                 "previo": periodos_previos(previos, p["id"]) if p["pais"] == "PE" else [],
                 "div_bancada": div.get((p["camara"], p["bancada"])), "hoja": hojas.get(p["id"])} for p in integrantes()]
    elif tipo == "dijo_persona":
        from consultas import posturas
        from consultas.integrantes import integrantes
        from consultas.personas import en_medios
        gente, pe = integrantes(), connect_ro("proyectos.db")
        p = next((x for x in gente if x["id"] == a["persona"]), None)
        return {**posturas.dijo(pe, a["pais"], a["persona"], a["nombre"], gente),
                "medios": en_medios(pe, p, gente) if p else []}
    elif tipo == "debate_pl":
        from consultas import posturas
        from consultas.integrantes import integrantes
        return posturas.debate(connect_ro("proyectos.db"), connect_ro("proyectos_ec.db"), a["pais"], str(a["pl"]), integrantes())
    elif tipo == "ficha_persona":
        from alerts import pls_seguidos
        from consultas import personas
        return personas.ficha(connect_ro("proyectos.db"), connect_ro("proyectos_ec.db"), a["pais"], a["persona"], set(pls_seguidos.lista()))
    elif tipo == "por_tema":
        from consultas import personas
        from consultas.integrantes import integrantes
        return personas.por_tema(connect_ro("proyectos.db"), connect_ro("proyectos_ec.db"), a["pais"], a["camara"], a["q"],
                                 [m for m in integrantes() if m["camara"] == a["camara"]])
    elif tipo == "resena_persona":  # la pagina oficial casi nunca trae reseña: Wikipedia, aparte para no frenar la ficha
        from consultas.integrantes import resena_wiki
        return resena_wiki(a["pais"], a["nombre"])
    elif tipo == "seguir_pl":
        from alerts import pls_seguidos
        if a.get("si"):
            pls_seguidos.seguir(a["pais"], str(a["pl"]), a["titulo"], a.get("estado"), a.get("url"), usuario)
        else:
            pls_seguidos.dejar(a["pais"], str(a["pl"]))
    elif tipo == "bandeja":
        from alerts import bandeja
        bandeja.marcar(a["clave"], a.get("estado"), usuario, a.get("titulo"), a.get("item"))
    elif tipo == "cliente_espacio":
        from alerts import trafico
        agenda = [{**x, "cuando": _cuando(x)} for x in _agenda(conexion())]
        return trafico.datos(a["cliente"], a["desde"], agenda)
    elif tipo == "cliente_word":
        import base64
        from alerts import trafico
        formato = a.get("formato") or "trafico"
        hecho = trafico.redactar(a["cliente"], a["items"], formato=formato)
        return base64.b64encode(trafico.word(a["cliente"], hecho, formato)).decode()
    elif tipo == "deshacer":
        deshacer_descarte(int(a["id"]))
        pagina.load_noticias.clear()
    elif tipo == "combinadas":
        registrar_combinadas([int(i) for i in a["ids"]], usuario)
    elif tipo == "sugerencia":
        from clasificador.decisiones_store import registrar_decision
        registrar_decision(sugerencia_id=a["id"], decision=a["decision"])
        peru.sugerencias_pendientes.clear()
    elif tipo == "seguir":
        from alerts.seguimiento_store import set_seguidas
        set_seguidas(set(a["comisiones"]))
    elif tipo == "transcribir":
        from noticias.videos import pedir_transcripcion
        pedir_transcripcion(a["video_id"], a["autoridad"], a["pais"], a["titulo"])
    elif tipo == "borradores":
        return store.cargar(BORRADORES, [], ttl=30)
    elif tipo == "borrador_fuera":
        store.actualizar(BORRADORES, lambda bs: [b for b in bs if b.get("id") != a["id"]], f"alertas: borrador {a['id']} fuera", [])
    elif tipo == "chat_inicio":
        material = a["material"]
        primero = material["items"][0]
        contexto = contexto_relacionado(f"{primero['titulo']}. {primero.get('resumen') or ''}", pais=primero.get("pais"),
                                        excluir_url=primero.get("url"))
        prompt = mensaje_inicial(material, contexto)
        # con el prompt de vuelta aunque falle Gemini: si no, el material se pierde y no hay como reintentar
        try:
            return {"prompt": prompt, **_responder(a["cliente"], [], prompt)}
        except Exception as e:
            return {"prompt": prompt, "error": str(e)}
    elif tipo == "chat":
        prompt = a["prompt"]
        if a.get("revisar"):  # boton Revisar: la version a la derecha (puede estar editada a mano) contra la fuente
            prompt = f"{REVISION}\n\nAlerta a revisar:\n{a['actual']}"
        return _responder(a["cliente"], a["historia"], prompt)
    elif tipo == "guardar_alerta":
        historial.agregar(a["cliente"], historial.entrada(a["titulo"], a["texto"], a["pais"], a["url"] or None, a["linea"] or None), autor=usuario)
        if a.get("borrador"):
            store.actualizar(BORRADORES, lambda bs: [b for b in bs if b.get("id") != a["borrador"]], f"alertas: borrador {a['borrador']} fuera", [])
    elif tipo == "buscar":
        return _buscar(a)
    elif tipo == "total_cerebro":
        conn = conexion()
        return conn.execute("SELECT count(*) FROM items").fetchone()[0] if conn else None
    elif tipo == "preguntar_cerebro":
        return _preguntar_cerebro(a["pregunta"])
    elif tipo == "resumen":
        return _resumen()
    elif tipo == "resumen_nuevo":
        m = q.material(conexion())
        return {"fecha": q._lima_ahora().strftime("%d/%m %H:%M"), "texto": q.escribir(m).strip(), "cuenta": {k: len(v) for k, v in m.items()}}
    else:
        raise ValueError(f"accion desconocida: {tipo}")
    return None
