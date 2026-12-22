"""Publicaciones de X y Facebook al pipeline de noticias. Solo lectura.

Cada cuenta es una fuente más de noticias (tipo twitter/facebook): lo que
entra pasa por el mismo filtro por cliente que el resto (digest -> Telegram y
correo) y se ve en las páginas de Noticias de la app.

X se lee con XActions y la sesión de la cuenta de Nicolas (secreto X_COOKIES).
Sin sesión X devuelve publicaciones populares viejas, no las últimas: antes de
leer se prueba una cuenta que publica a diario y, si sale vieja, se avisa una
vez por Telegram y no se insiste. Facebook se lee sin sesión (noticias/facebook.py).

Volumen bajo: a lo sumo una lectura cada 4 horas (app_state), y el workflow
solo lo llama en 3 horarios.

    python -X utf8 -m noticias.redes --db proyectos.db [--forzar] [--solo x|facebook] [--prueba]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from noticias import facebook

_T, _B, _S, _G, _I = ["todos"], ["bayer"], ["syngenta"], ["google"], ["incode"]
_CROP, _TECH = _B + _S, _G + _I

# Cuentas de X que se leen: FUENTES_X_2026 menos los medios (ya se leen por su
# web, y en X repiten sus titulares decenas de veces al día) y menos las que no
# publican desde hace meses (revisadas una por una el 18/12/2026).
X_SIN_ACTIVIDAD: set[str] = set()  # se completa con la revisión del 18/12
X_EXTRA = [  # instituciones del historial de alertas que no estaban en FUENTES_X_2026
    ("EC", "Temas Agrarios", "Agrocalidad", "AgrocalidadEC", _CROP),
    ("PE", "Temas Salud", "Minsa", "Minsa_Peru", _B),
]
# Publica a diario: si su última publicación es vieja, la sesión de X se cayó.
X_TESTIGO = "Minsa_Peru"

FB = {  # nombre en facebook.PAGINAS -> (pais, categoria, clientes)
    "Agrocalidad": ("EC", "Temas Agrarios", _CROP),
    "Agricultura y Pesca (MDEP)": ("EC", "Temas Agrarios", _CROP),
    "Producción (MDEP)": ("EC", "Institucion", _T),
    "Ministerio de Salud Pública": ("EC", "Temas Salud", _B),
    "IESS": ("EC", "Temas Salud", _B),
    "SERCOP": ("EC", "Institucion", _B + _G),
    "Asamblea Nacional": ("EC", "Institucion", _T),
    "Presidencia": ("EC", "Institucion", _T),
    "Secretaría de Comunicación": ("EC", "Institucion", _T),
    "Registro Civil": ("EC", "Temas Tech", _I),
    "Superintendencia de Bancos": ("EC", "Temas Tech", _I),
    "Senasa": ("PE", "Temas Agrarios", _CROP),
    "Midagri": ("PE", "Temas Agrarios", _CROP),
    "Minsa": ("PE", "Temas Salud", _B),
    "EsSalud": ("PE", "Temas Salud", _B),
    "Susalud": ("PE", "Temas Salud", _B),
    "RENIEC": ("PE", "Temas Tech", _I),
    "SBS": ("PE", "Temas Tech", _I),
    "PCM": ("PE", "Institucion", _T),
    "MEF": ("PE", "Institucion", _T),
    "MTC": ("PE", "Institucion", _CROP + _G),
    "Osiptel": ("PE", "Temas Tech", _G),
    "Indecopi": ("PE", "Temas Tech", _TECH),
    "Minjus (protección de datos)": ("PE", "Temas Tech", _TECH),
    "Tribunal Constitucional": ("PE", "Institucion", _T),
    "Congreso": ("PE", "Institucion", _T),
    "Salud con Lupa": ("PE", "Temas Salud", _B),
}

DIAS = 3          # en la primera lectura de una cuenta no se trae nada más viejo
CLAVE = "redes_ultima_lectura"
CLAVE_X_CAIDA = "redes_x_sesion_caida"
CLI_X = os.environ.get("XACTIONS_CLI") or shutil.which("xactions") or \
    str(Path.home() / ".xactions-mcp/node_modules/xactions/src/cli/index.js")


def _handle(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[1]


def cuentas_x() -> list[dict]:
    from noticias.fuentes import FUENTES_X_2026, _SIN_GN
    out = []
    for f in FUENTES_X_2026:
        h = _handle(f["url"])
        if h not in _SIN_GN and h not in X_SIN_ACTIVIDAD:
            out.append({"pais": f["pais"], "categoria": f["categoria"], "handle": h,
                        "nombre": f["nombre"].removeprefix("X - "), "clientes": f["clientes"]})
    out += [{"pais": p, "categoria": c, "nombre": n, "handle": h, "clientes": cl}
            for p, c, n, h, cl in X_EXTRA]
    return out


def fuentes_redes() -> list[dict]:
    """Filas del catálogo (noticias_fuentes). Van en all_fuentes() para que
    `cli seed` no las desactive como huérfanas; run_sync no las scrapea
    (tipo twitter/facebook no está en solo_scrapeables)."""
    filas = [{"pais": c["pais"], "categoria": c["categoria"], "nombre": f"X @{c['handle']}",
              "url": f"https://x.com/{c['handle']}", "tipo": "twitter", "activa": 1,
              "clientes": c["clientes"], "notas": f"Publicaciones de {c['nombre']} en X (noticias/redes.py)."}
             for c in cuentas_x()]
    for grupo in facebook.PAGINAS.values():
        for nombre, usuario in grupo.items():
            pais, cat, clientes = FB[nombre]
            filas.append({"pais": pais, "categoria": cat, "nombre": f"Facebook {nombre}",
                          "url": f"https://www.facebook.com/{usuario}", "tipo": "facebook", "activa": 1,
                          "clientes": clientes, "notas": "Publicaciones de su página de Facebook (noticias/redes.py)."})
    return filas


def _titulo(texto: str) -> str:
    """Primera línea útil, sin enlaces cortos, hasta ~160 caracteres."""
    t = re.sub(r"https?://t\.co/\S+", "", texto).strip()
    linea = next((x.strip() for x in t.splitlines() if len(x.strip()) >= 20), t.replace("\n", " "))
    return linea if len(linea) <= 160 else linea[:157].rsplit(" ", 1)[0] + "…"


def item_x(tw: dict) -> dict:
    texto = tw.get("fullText") or tw.get("text") or ""
    enlaces = [u for u in tw.get("urls") or [] if "x.com/" not in u]
    resumen = re.sub(r"\s*https?://t\.co/\S+", "", texto).strip()
    if enlaces:
        resumen += "\n" + "\n".join(enlaces)
    fecha = datetime.fromisoformat(tw["timeParsed"].replace("Z", "+00:00"))
    return {"url": tw["permanentUrl"], "titulo": _titulo(texto), "resumen": resumen[:2000],
            "fecha_pub": fecha.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "autor": "@" + tw.get("username", ""), "tags": None}


def item_fb(p: dict) -> dict | None:
    if not p.get("enlace") or not p.get("texto"):
        return None
    fecha = None
    if p.get("fecha"):  # hora de Perú/Ecuador (UTC-5)
        fecha = (datetime.strptime(p["fecha"], "%Y-%m-%d %H:%M") + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"url": p["enlace"], "titulo": _titulo(p["texto"]), "resumen": p["texto"][:2000],
            "fecha_pub": fecha, "autor": None, "tags": None}


def tuits(handle: str, limite: int = 10) -> list[dict]:
    cmd = ([CLI_X] if not CLI_X.endswith(".js") else ["node", CLI_X]) + ["tweets", handle, "-l", str(limite), "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if "[" not in r.stdout:
        raise RuntimeError((r.stderr or r.stdout)[-300:])
    return [t for t in json.loads(r.stdout[r.stdout.index("["):]) if not t.get("isRetweet")]


def _avisar(msg: str) -> None:
    try:
        from congreso_live.notify import enviar_whatsapp
        enviar_whatsapp(msg)
    except Exception as e:
        print(f"[redes] no pude avisar: {e}")


def _estado(db, clave, valor=None):
    db.conn.execute("CREATE TABLE IF NOT EXISTS app_state (k TEXT PRIMARY KEY, v TEXT)")
    if valor is None:
        fila = db.conn.execute("SELECT v FROM app_state WHERE k=?", (clave,)).fetchone()
        return json.loads(fila[0]) if fila else None
    db.conn.execute("INSERT OR REPLACE INTO app_state VALUES (?, ?)", (clave, json.dumps(valor)))
    db.conn.commit()


def sesion_x_viva() -> bool:
    try:
        ult = max(t["timeParsed"] for t in tuits(X_TESTIGO, 5))
    except Exception as e:
        print(f"[redes] X no responde: {e}")
        return False
    return ult >= (datetime.now(timezone.utc) - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S")


def _guardar(db, ids: dict, nombre: str, items: list[dict], desde: str, stats: dict) -> None:
    for it in items:
        if it["fecha_pub"] and it["fecha_pub"] < desde:
            continue
        nuevo, _ = db.upsert_noticia(ids[nombre], it)
        stats["nuevas"] += nuevo


def leer_x(db, ids: dict, desde: str, stats: dict) -> None:
    if not sesion_x_viva():
        if not _estado(db, CLAVE_X_CAIDA):
            _avisar("⚠️ La sesión de X se cerró: el lector de X quedó en pausa. "
                    "Hay que exportar de nuevo las cookies de x.com y actualizar el secreto X_COOKIES.")
            _estado(db, CLAVE_X_CAIDA, True)
        stats["x_sesion"] = "caída"
        return
    _estado(db, CLAVE_X_CAIDA, False)
    for c in cuentas_x():
        try:
            _guardar(db, ids, f"X @{c['handle']}", [item_x(t) for t in tuits(c["handle"])], desde, stats)
            stats["x"] += 1
        except Exception as e:
            stats["errores"].append(f"X @{c['handle']}: {str(e)[:120]}")
        time.sleep(2)  # ponytail: pausa fija; X no publica límites para lectura con sesión


def leer_facebook(db, ids: dict, desde: str, stats: dict) -> None:
    for grupo in facebook.PAGINAS.values():
        for nombre, usuario in grupo.items():
            try:
                r = asyncio.run(facebook.leer(usuario, None, 10))
                _guardar(db, ids, f"Facebook {nombre}", [i for i in map(item_fb, r["publicaciones"]) if i], desde, stats)
                stats["facebook"] += 1
            except Exception as e:
                stats["errores"].append(f"Facebook {nombre}: {str(e)[:120]}")


def run(db_path: str, forzar: bool = False, solo: str | None = None) -> dict:
    from noticias.db import Database
    with Database(db_path) as db:
        db.init_schema()
        ultima = _estado(db, CLAVE)
        ahora = datetime.now(timezone.utc)
        if not forzar and ultima and ahora - datetime.fromisoformat(ultima) < timedelta(hours=4):
            return {"omitido": f"última lectura {ultima}"}
        ids = {f["nombre"]: db.upsert_fuente(f) for f in fuentes_redes()}
        desde = (ahora - timedelta(days=DIAS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stats = {"x": 0, "facebook": 0, "nuevas": 0, "errores": []}
        if solo in (None, "x"):
            leer_x(db, ids, desde, stats)
        if solo in (None, "facebook"):
            leer_facebook(db, ids, desde, stats)
        _estado(db, CLAVE, ahora.isoformat())
        return stats


def _prueba() -> None:
    tw = {"fullText": "🌱 En 2026, el SENASA impulsó 595 Escuelas de Campo.\n\nMás: https://t.co/JLk https://t.co/lbs",
          "username": "Senasa_Peru", "timeParsed": "2026-12-17T20:45:42.000Z",
          "urls": ["https://www.gob.pe/x"], "permanentUrl": "https://x.com/Senasa_Peru/status/1"}
    it = item_x(tw)
    assert it["titulo"] == "🌱 En 2026, el SENASA impulsó 595 Escuelas de Campo.", it
    assert "t.co" not in it["resumen"] and it["resumen"].endswith("https://www.gob.pe/x")
    assert it["fecha_pub"] == "2026-12-17T20:45:42Z"
    fb = item_fb({"enlace": "https://www.facebook.com/a/posts/1", "texto": "Agrocalidad informa a los productores",
                  "fecha": "2026-12-17 19:34"})
    assert fb["fecha_pub"] == "2026-12-18T00:34:00Z"
    assert item_fb({"enlace": None, "texto": "x"}) is None
    assert len(_titulo("a " * 200)) <= 160
    nombres = [f["nombre"] for f in fuentes_redes()]
    assert len(nombres) == len(set(nombres)) and set(FB) == {n for g in facebook.PAGINAS.values() for n in g}
    print("ok", len(nombres), "fuentes")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="proyectos.db")
    ap.add_argument("--forzar", action="store_true")
    ap.add_argument("--solo", choices=["x", "facebook"])
    ap.add_argument("--prueba", action="store_true")
    a = ap.parse_args()
    if a.prueba:
        _prueba()
    else:
        print(json.dumps(run(a.db, a.forzar, a.solo), ensure_ascii=False, indent=1))
