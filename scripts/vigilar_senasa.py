"""Avisa por Telegram apenas salga algo sobre los cinco plaguicidas suspendidos
en Peru (glifosato, clorpirifos, metomil, imidacloprid y clotianidina). El Senasa
dijo que cierra la reevaluacion el 23/12/2026.

Corre cada ~10 min en vigilar-congreso.yml. Mira normas, noticias y
publicaciones de gob.pe, El Peruano, Salud con lupa y Google News.

Uso: python scripts/vigilar_senasa.py [--estado vistos.json] [--mostrar]
     python scripts/vigilar_senasa.py test
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from congreso_live.notify import enviar_whatsapp  # noqa: E402
from noticias import el_peruano  # noqa: E402

# ponytail: fechas fijas; el plan de vigilancia que ordeno el TC vence en mayo de 2027.
DESDE, HASTA = date(2026, 12, 18), date(2027, 6, 30)
UA = {"User-Agent": "Mozilla/5.0"}
# Ya conocidos al crear el vigilante: cambios de director del 17 al 19/12 y
# notas que Salud con lupa tenia en portada el 22/12.
CONOCIDOS = ("8957460-218-2026", "8951698-217-2026",
             "/digesa-recomendo-levantar-la-suspension-del-glifosato-cuatro-dias",
             "/senasa-retira-del-cargo-al-director-que-defendio",
             "/el-estado-sabia-donde-fallaba-el-control-de-pesticidas",
             "/del-campo-al-cuerpo-la-exposicion-prolongada-a-pesticidas",
             "/tras-reunirse-con-fabricantes-de-pesticidas")

TEMA = re.compile(r"(?i)plaguicid|pesticid|agroqu[ií]mic|glifosato|clorpirif|metomil|"
                  r"imidaclopr|clotianidin|reevaluaci[oó]n|insumos agr[oí]|diaia")
# gob.pe corta el resumen: en las normas del Senasa bastan estas palabras.
MEDIDA = re.compile(r"(?i)suspen|prohib|cancel|levant|prorrog|restring|tribunal|"
                    r"sentencia|registro|ingrediente|insumos|inocuidad")
PERU = re.compile(r"(?i)\bper[uú]\b|peruan|digesa|midagri|minagri|\bTC\b|"
                  r"tribunal constitucional|senasa")
OTRO_PAIS = re.compile(r"(?i)argentin|\.com\.ar\b|bonaeren|costa rica|honduras|"
                       r"dominican|ecuador|colombia|m[eé]xico|brasil|paraguay|uruguay")
MESES = {m: i for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre "
    "noviembre diciembre".split(), 1)} | {"setiembre": 9}

# (institucion, tipos de contenido)
GOBPE = [("senasa", ("normas", "noticias", "publicaciones")),
         ("midagri", ("normas", "noticias")),
         ("minsa", ("normas", "noticias")),   # Digesa publica aqui
         ("pcm", ("normas", "noticias"))]


def _limpio(t: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()


def fecha_es(t: str | None) -> date | None:
    m = re.search(r"(\d{1,2}) de (\w+) de (\d{4})", t or "")
    return date(int(m[3]), MESES[m[2].lower()], int(m[1])) if m and m[2].lower() in MESES else None


def es_prensa(t: str) -> bool:
    return bool(TEMA.search(t) and PERU.search(t) and not OTRO_PAIS.search(t))


def _gobpe(inst: str, tipo: str) -> list[tuple[str, str]]:
    r = requests.get("https://www.gob.pe/busquedas.json", headers=UA, timeout=25, params={
        "contenido[]": tipo, "institucion[]": inst, "sheet": 1, "sort_by": "recent"})
    r.raise_for_status()
    out = []
    for x in r.json()["data"]["attributes"]["results"]:
        ruta = re.search(r'href="([^"]+)"', x.get("url") or "")
        f = fecha_es(x.get("publication"))
        texto = f"{_limpio(x['url'])}. {_limpio(x.get('content'))}" if ruta else ""
        amplio = inst == "senasa" and tipo == "normas" and MEDIDA.search(texto)
        if f and f >= DESDE and (amplio or TEMA.search(texto) or TEMA.search(ruta[1])):
            out.append(("https://www.gob.pe" + ruta[1], f"🚨 OFICIAL ({inst.upper()}): {texto[:350]}"))
    return out


def _peruano() -> list[tuple[str, str]]:
    s = el_peruano._make_session()
    s.headers.update(el_peruano.HEADERS)
    hoy = el_peruano.ahora_lima().date()
    out = []
    for d in (hoy - timedelta(days=1), hoy):  # las extraordinarias salen de noche
        dia = d.strftime("%Y%m%d")
        for it in el_peruano.fetch_range(s, dia, dia):
            t = f"{it['sector']} {it['tipo']} {it['numero']}: {it['titulo']}"
            if TEMA.search(t):
                out.append((it["url"], f"🚨 OFICIAL (El Peruano): {t[:350]}"))
    return out


def _lupa() -> list[tuple[str, str]]:
    r = requests.get("https://saludconlupa.com/", headers=UA, timeout=25)
    r.raise_for_status()
    # El medio solo cubre Peru: basta el tema.
    out = {}
    for ruta in re.findall(r'href="((?:https://saludconlupa\.com)?/noticias/[^"#?]+/)"', r.text):
        url = ruta if ruta.startswith("http") else "https://saludconlupa.com" + ruta
        t = url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        if re.search(TEMA, t) or "senasa" in t or "digesa" in t:
            out[url] = f"Prensa: {t.capitalize()} - Salud con lupa"
    return list(out.items())


def _google(q: str) -> list[tuple[str, str]]:
    r = requests.get("https://news.google.com/rss/search", headers=UA, timeout=25, params={
        "q": f"{q} when:1d", "hl": "es-419", "gl": "PE", "ceid": "PE:es-419"})
    r.raise_for_status()
    out = []
    for it in re.findall(r"<item>(.*?)</item>", r.text, re.S):
        t = html.unescape(re.search(r"<title>(.*?)</title>", it)[1])
        if es_prensa(t):
            out.append((re.search(r"<link>(.*?)</link>", it)[1], f"Prensa: {t}"))
    return out


def recolectar() -> tuple[dict[str, str], list[str]]:
    tareas = {f"gob.pe {i} {t}": (_gobpe, i, t) for i, ts in GOBPE for t in ts}
    tareas |= {"El Peruano": (_peruano,), "Salud con lupa": (_lupa,)}
    tareas |= {f"Google {q}": (_google, q) for q in (
        "Senasa plaguicidas Perú", "Senasa glifosato", "Digesa glifosato", "clorpirifos metomil Perú",
        "imidacloprid clotianidina Perú", "plaguicidas Tribunal Constitucional Perú")}
    halladas, fallas = {}, []
    with ThreadPoolExecutor(5) as ex:
        futuros = {n: ex.submit(f, *a) for n, (f, *a) in tareas.items()}
        for n, fu in futuros.items():
            try:
                halladas.update(fu.result())
            except Exception as e:
                fallas.append(n)
                print(f"::warning title=vigilar_senasa::fallo {n}: {type(e).__name__}")
    return halladas, fallas


def clave(url: str, desc: str) -> str:
    # Google News cambia el enlace de una misma nota: la prensa se reconoce por titulo.
    return desc if "news.google.com" in url else url


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--estado", default="vigilar_senasa.json")
    ap.add_argument("--mostrar", action="store_true", help="lista sin enviar ni guardar")
    a = ap.parse_args()
    if date.today() > HASTA:
        print("[senasa] vigilancia vencida")
        return 0
    p = Path(a.estado)
    vistos = set(json.loads(p.read_text(encoding="utf-8"))) if p.exists() else set()
    halladas, fallas = recolectar()
    nuevos = {u: d for u, d in halladas.items()
              if clave(u, d) not in vistos and not any(c in u for c in CONOCIDOS)}
    print(f"[senasa] {len(halladas)} del tema, {len(nuevos)} nuevas, {len(fallas)} fuentes con falla")
    if a.mostrar:
        for u, d in nuevos.items():
            print("-", d, "\n ", u[:150])
        return 0
    # Lo oficial primero; de a 6 para no pasar el limite de Telegram.
    orden = sorted(nuevos.items(), key=lambda x: not x[1].startswith("🚨"))
    for i in range(0, len(orden), 6):
        lote = orden[i:i + 6]
        msg = "🇵🇪 Plaguicidas suspendidos (Senasa): novedades\n\n" + "\n\n".join(
            f"{d}\n{u}" for u, d in lote)
        if not enviar_whatsapp(msg):  # sin envio no se marca: se reintenta
            return 1
        vistos.update(clave(u, d) for u, d in lote)
        p.write_text(json.dumps(sorted(vistos), ensure_ascii=False), encoding="utf-8")
    return 0


def _test():
    assert fecha_es(" 4 de diciembre de 2026 -  3:00 p. m.") == date(2026, 12, 4)
    assert fecha_es(None) is None
    assert es_prensa("Senasa levanta la suspensión del glifosato")
    assert es_prensa("Perú prohíbe el metomil tras fallo del TC")
    assert not es_prensa("Senasa Argentina prohíbe el clorpirifos")
    assert not es_prensa("El glifosato y el poder de las transnacionales | Opinión - Jornada")
    assert not es_prensa("Senasa recuerda requisitos para viajar con mascotas")
    assert MEDIDA.search("Artículo 1.- LEVANTAR la suspensión dispuesta mediante ...")
    assert TEMA.search("/institucion/senasa/normas-legales/1-0099-2026-midagri-senasa-diaia")
    print("OK vigilar_senasa")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        _test()
        sys.exit(0)
    sys.exit(main())
