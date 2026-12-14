"""Votaciones nominales del Pleno bicameral (tablas de votaciones/pleno_bicameral.py):
como voto cada uno en un PL o un congresista, y disciplina de bancada.

Los PDF truncan nombres distinto segun la pagina ("FLORES RUIZ, VICTOR" vs
"FLORES RUIZ, VICTOR SEFERINO"): se identifica al congresista por camara +
apellidos (lo que va antes de la coma), sin tildes.
"""
from __future__ import annotations

import collections
import difflib
import functools
import re
import sqlite3

from core.text import norm

_POSTURAS = ("SI", "NO", "ABST")  # lo demas (AUS, licencias, SINRESP) no es postura


def _letras(s: str) -> str:
    return re.sub(r"[^a-z]", "", s)


@functools.lru_cache(maxsize=4096)
def clave_congresista(camara: str, nombre: str) -> str:
    """'senado:matute charun': el id de integrantes() de quien firma la votacion.
    Las actas cortan apellidos ("JAUREGUI MARTINEZ DE..."), el OCR los pega
    ("ARMACANQUIMORALES") o pone punto en vez de coma: si no hay coincidencia
    exacta se busca un unico integrante con las mismas letras al inicio, o uno
    casi igual. Sin coincidencia queda la clave del acta."""
    # ponytail: dos congresistas con los mismos dos apellidos en la misma camara se juntan
    base = norm(re.split(r"[,.]", nombre)[0])
    clave = f"{camara}:{base}"
    ids = _ids(camara)
    if not ids or clave in ids:
        return clave
    letras = _letras(base)
    if len(letras) >= 6:
        prefijo = [i for i, l in ids.items() if l.startswith(letras) or letras.startswith(l)]
        if len(prefijo) == 1:
            return prefijo[0]
        casi = difflib.get_close_matches(letras, list(ids.values()), n=2, cutoff=0.85)
        if len(casi) == 1:
            return next(i for i, l in ids.items() if l == casi[0])
    return clave


_IDS: dict[str, dict[str, str]] = {}


def _ids(camara: str) -> dict[str, str]:
    """{id: letras de los apellidos} de la camara; vacio si no hay lista (tests, EC)."""
    if camara not in _IDS:
        try:
            from consultas.integrantes import integrantes
            _IDS[camara] = {p["id"]: _letras(p["id"].split(":", 1)[1]) for p in integrantes() if p["camara"] == camara}
        except Exception:  # sin la copia de integrantes se cruza solo por coincidencia exacta
            _IDS[camara] = {}
    return _IDS[camara]


def _votos(conn: sqlite3.Connection, where: str = "", params=()) -> list[dict]:
    sql = ("SELECT v.id, v.camara, v.fecha, v.hora, v.asunto, v.pl_cod_tipo_parl, v.pley_num, "
           "n.congresista, n.bancada, n.voto FROM votacion_pleno v "
           "JOIN voto_pleno_nominal n ON n.votacion_id = v.id WHERE v.tipo = 'votacion' " + where +
           " ORDER BY v.fecha, v.hora, n.congresista")
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def votos_de_pl(conn: sqlite3.Connection, pley_num: int, cod_tipo_parl: str | None = None) -> list[dict]:
    """Todas las votaciones del Pleno que mencionan el PL, con el voto de cada uno."""
    if cod_tipo_parl:
        return _votos(conn, "AND v.pley_num = ? AND v.pl_cod_tipo_parl = ?", (pley_num, cod_tipo_parl))
    return _votos(conn, "AND v.pley_num = ?", (pley_num,))


_LICENCIAS = ("LO", "LE", "LV", "LP")
# los PDF usan siglas; algunas hojas ponen PCO y otras OBRAS para la misma bancada
SIGLAS_PE = {"FP": "Fuerza Popular", "RP": "Renovación Popular", "JP": "Juntos por el Perú", "AN": "Ahora Nación",
             "PBG": "Partido del Buen Gobierno", "PCO": "Partido Cívico Obras", "OBRAS": "Partido Cívico Obras"}
# como se nombra a cada bancada en los informes: "(Fuerza Popular / derecha / oficialismo)"
ORIENTACION_PE = {"Fuerza Popular": "derecha / oficialismo", "Renovación Popular": "derecha / oficialismo",
                  "Juntos por el Perú": "izquierda / oposición", "Ahora Nación": "centro-izquierda / oposición",
                  "Partido del Buen Gobierno": "centro / oposición", "Partido Cívico Obras": "centro / oposición"}


def etiqueta(bancada: str) -> str:
    b = SIGLAS_PE.get(bancada, bancada)
    return f"{b} / {ORIENTACION_PE[b]}" if b in ORIENTACION_PE else b


def bancadas(conn: sqlite3.Connection, camara: str) -> list[dict]:
    """Por bancada: en cuantas votaciones se dividio (alguien voto distinto a la
    mayoria de su bancada), % de votos con la mayoria y % de veces que no voto
    estando habilitado (ausente o sin responder; las licencias no cuentan)."""
    por = collections.defaultdict(lambda: collections.defaultdict(list))
    for v in _votos(conn, "AND v.camara = ?", (camara,)):
        por[SIGLAS_PE.get(v["bancada"], v["bancada"])][v["id"]].append(v["voto"])
    out = []
    for b, vots in por.items():
        con = postura = divididas = no_voto = habil = 0
        for vs in vots.values():
            em = [x for x in vs if x in _POSTURAS]
            if em:
                top = collections.Counter(em).most_common(1)[0][1]
                con, postura, divididas = con + top, postura + len(em), divididas + (top < len(em))
            no_voto += sum(x in ("AUS", "SINRESP") for x in vs)
            habil += sum(x not in _LICENCIAS for x in vs)
        out.append({"bancada": b, "etiqueta": etiqueta(b), "votaciones": len(vots), "divididas": divididas,
                    "pct_unidad": round(100 * con / postura, 1) if postura else None,
                    "pct_no_vota": round(100 * no_voto / habil, 1) if habil else None})
    return sorted(out, key=lambda x: -x["divididas"])


def disciplina(conn: sqlite3.Connection, camara: str | None = None) -> list[dict]:
    """Por congresista: votaciones con postura (SI/NO/ABST) y % en que voto
    igual que la mayoria de su bancada en esa votacion. Si la bancada empata
    no hay mayoria y esa votacion no cuenta. Ordenado del menos alineado."""
    votos = [v for v in _votos(conn) if v["voto"] in _POSTURAS and (camara is None or v["camara"] == camara)]
    por_bancada = collections.defaultdict(collections.Counter)
    for v in votos:
        por_bancada[(v["id"], v["bancada"])][v["voto"]] += 1
    acc = {}
    for v in votos:
        top = por_bancada[(v["id"], v["bancada"])].most_common(2)
        if len(top) == 2 and top[0][1] == top[1][1]:
            continue
        k = clave_congresista(v["camara"], v["congresista"])
        a = acc.setdefault(k, {"camara": v["camara"], "congresista": v["congresista"], "bancada": v["bancada"],
                               "votaciones": 0, "alineado": 0})
        if len(v["congresista"]) > len(a["congresista"]):
            a["congresista"] = v["congresista"]
        a["votaciones"] += 1
        a["alineado"] += v["voto"] == top[0][0]
    for a in acc.values():
        a["pct_alineado"] = round(100 * a["alineado"] / a["votaciones"], 1)
    return sorted(acc.values(), key=lambda a: (a["pct_alineado"], a["congresista"]))
