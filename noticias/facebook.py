"""Lector de páginas públicas de Facebook (Playwright, sin cuenta ni API).

Lo usan scripts/mcp_facebook.py (servidor MCP) y noticias/redes.py (GitHub).
Facebook cambia su página seguido: si deja de traer publicaciones, correr
python -X utf8 -m noticias.facebook --prueba y ajustar los selectores de _JS.
"""
from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

SESION = Path.home() / ".redes-sesion" / "facebook.json"

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
_MSG = 'div[data-ad-preview="message"], div[data-ad-comet-preview="message"]'

# Páginas oficiales verificadas una por una (el título de la página coincide
# con la entidad). Nombre -> usuario o profile.php?id=... de Facebook.
# Verificadas el 17/12/2026 sin sesión: enlace tomado de gob.pe o de la web
# oficial de la entidad, nombre oficial en el título y publicaciones de esa
# semana. Entidades elegidas por las que más aparecen en historial_alertas.md.
# Sin página legible sin sesión (se siguen por su web en noticias/fuentes.py):
#   ARCSA (ArcsaEcuador: "contenido no disponible"; su X Arcsa_Ec sin
#   publicaciones nuevas visibles), Corte Constitucional EC (Facebook da error
#   sin sesión), SPDP (su web solo enlaza LinkedIn). Digesa, Digemid y Cenares
#   no tienen página propia en gob.pe: publican por la del Minsa.
#   Ministerio de Telecomunicaciones EC: última publicación en julio 2026.
# Comisiones de la Asamblea: congreso_live/facebook_ec.PAGINAS.
PAGINAS: dict[str, dict[str, str]] = {
    "Ecuador": {
        "Agrocalidad": "agrocalidadecuador",
        "Agricultura y Pesca (MDEP)": "AgriculturaEcuador",
        "Producción (MDEP)": "ProduccionEcu",
        "Ministerio de Salud Pública": "SaludEcuador",
        "IESS": "IESSecu",
        "SERCOP": "SercopEcuador",
        "Asamblea Nacional": "asambleanacional",
        "Presidencia": "PresidenciaEc",
        "Secretaría de Comunicación": "ComunicacionEcuador",
        "Registro Civil": "registrocivilec",
        "Superintendencia de Bancos": "SuperintendenciadeBancosEc",
    },
    "Perú": {
        "Senasa": "senasaperu",
        "Midagri": "midagriperu",
        "Minsa": "minsaperu",
        "EsSalud": "EsSaludPeruOficial",
        "Susalud": "susalud.peru",
        "RENIEC": "RENIECPERU",
        "SBS": "sbsperu",
        "PCM": "PCMPERU",
        "MEF": "PeruMEF",
        "MTC": "MTC.Peru",
        "Osiptel": "OsiptelOficial",
        "Indecopi": "IndecopiOficial",
        "Minjus (protección de datos)": "MinjusPeru",
        "Tribunal Constitucional": "tribunalconstitucionalperu",
        "Congreso": "CongresoPeru",
    },
    "Medios": {
        "Salud con Lupa": "saludconlupa",
    },
}


# Por publicación: el bloque completo (trae la fecha larga oculta) y su enlace
# propio, que es el primer link /posts/, /reel/, /videos/ o /photo con texto
# de hora ("2 h", "16 dic"). Los ?comment_id= son de comentarios: se saltan.
_JS = r"""(msgSel)=>{const out=[],seen=new Set();
for(const m of document.querySelectorAll(msgSel)){
  let el=m, ok=false; for(let i=0;i<20&&el.parentElement;i++){el=el.parentElement; if(el.getAttribute('role')==='article'||el.getAttribute('aria-posinset')){ok=true; break;}}
  if(!ok||seen.has(el)||el.querySelectorAll(msgSel).length!==1) continue; seen.add(el);
  let enlace=null;
  for(const a of el.querySelectorAll('a[href]')){
    const h=a.href; if(h.includes('comment_id')||h.includes('/stories/')||h.includes('/hashtag/')) continue;
    if(/\/(posts|reel|videos|permalink|photo)/.test(h)||h.includes('story_fbid')){enlace=h; break;}
  }
  out.push({bloque:el.innerText||'', texto:m.innerText||'', enlace});
} return out;}"""

_MESES = {m: i for i, m in enumerate(
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(), 1)}
_FECHA = re.compile(r"(\d{1,2}) de ([a-záéíóú]+) de (\d{4}) a las (\d{1,2}):(\d{2})\s*([ap])\.?\s*m", re.I)


def fecha_de(bloque: str) -> str | None:
    """'jueves, 17 de diciembre de 2026 a las 7:34 pm' -> '2026-12-17 19:34' (hora de Ecuador/Perú)."""
    m = _FECHA.search(bloque)
    if not m or m.group(2).lower() not in _MESES:
        return None
    d, mes, a, h, mi, ap = m.groups()
    h = int(h) % 12 + (12 if ap.lower() == "p" else 0)
    return datetime(int(a), _MESES[mes.lower()], int(d), h, int(mi)).strftime("%Y-%m-%d %H:%M")


def limpiar_enlace(url: str | None) -> str | None:
    if not url:
        return None
    base, _, q = url.partition("?")
    # photo/?fbid=... y permalink.php?story_fbid=...&id=... necesitan sus parámetros
    keep = [p for p in q.split("&") if p.split("=")[0] in ("fbid", "story_fbid", "id", "set", "v")]
    return base + ("?" + "&".join(keep) if keep else "")


def _url_pagina(pagina: str) -> str:
    pagina = PAGINAS_PLANAS.get(pagina.lower(), pagina)
    return pagina if pagina.startswith("http") else "https://www.facebook.com/" + pagina.lstrip("/")


async def _leer(pagina: str, desde: str | None, maximo: int) -> dict:
    from playwright.async_api import async_playwright
    url = _url_pagina(pagina)
    async with async_playwright() as p:
        b = await p.chromium.launch()
        try:
            # Con sesión (scripts/iniciar_sesion_redes.py facebook) no hay muro de ~18 publicaciones.
            pg = await b.new_page(user_agent=_UA, locale="es-EC", timezone_id="America/Guayaquil",
                                  viewport={"width": 1280, "height": 2000},
                                  storage_state=str(SESION) if SESION.exists() else None)
            await pg.goto(url, wait_until="domcontentloaded", timeout=45000)
            await pg.wait_for_timeout(5000)
            await _cerrar_aviso(pg)
            titulo = await pg.title()
            vistos: dict[str, dict] = {}  # Facebook saca del DOM lo ya pasado: se acumula
            sin_avance = 0
            muro = False
            mas_vieja = "?"
            leidas = 0
            for _ in range(12):  # ponytail: tope de scroll ~2-4 semanas de una página activa
                await _desplegar(pg)
                antes = len(vistos)
                for c in await pg.evaluate(_JS, _MSG):
                    x = {"fecha": fecha_de(c["bloque"]), "texto": limpiar_texto(c["texto"]),
                         "enlace": limpiar_enlace(c["enlace"])}
                    k = x["enlace"] or x["texto"][:100]
                    if k not in vistos or (_cortado(vistos[k]["texto"]) and not _cortado(x["texto"])):
                        vistos[k] = x
                fechas = [x["fecha"] for x in vistos.values() if x["fecha"]]
                # Las fijadas pueden ser viejas y salir primero: se corta por la más antigua vista.
                if len(vistos) >= maximo + 2 and (not desde or (fechas and min(fechas) < desde)):
                    break
                sin_avance = sin_avance + 1 if len(vistos) == antes else 0
                if sin_avance >= 3:
                    # Sin sesión Facebook muestra ~18 publicaciones y luego un muro fijo.
                    muro = await pg.locator('div[role="dialog"]').count() > 0
                    break
                await _cerrar_aviso(pg)
                await pg.mouse.wheel(0, 3000)
                await pg.wait_for_timeout(2000)
            posts = list(vistos.values())
            leidas = len(posts)
            mas_vieja = min((x["fecha"] for x in posts if x["fecha"]), default="?")
            if desde:
                posts = [x for x in posts if not x["fecha"] or x["fecha"] >= desde]
            posts.sort(key=lambda x: x["fecha"] or "", reverse=True)
            posts = posts[:maximo]
            # Lo que siguió cortado se lee en su propio enlace.
            for x in posts:
                if _cortado(x["texto"]) and x["enlace"]:
                    try:
                        await pg.goto(x["enlace"], wait_until="domcontentloaded", timeout=30000)
                        await pg.wait_for_timeout(3000)
                        await _cerrar_aviso(pg)
                        await _desplegar(pg)
                        inicio = _inicio(x["texto"])
                        candidatos = list(map(limpiar_texto, await pg.locator(_MSG).all_inner_texts()))
                        og = pg.locator('meta[property="og:title"]')
                        if await og.count():  # los reels no tienen mensaje visible: el texto va aquí
                            candidatos.append(texto_de_og(await og.first.get_attribute("content") or ""))
                        for t in candidatos:
                            if _compacto(inicio) in _compacto(t) and not _cortado(t) and len(t) > len(x["texto"]):
                                x["texto"] = t
                                break
                    except Exception:
                        pass
        finally:
            await b.close()
    avisos = []
    if not leidas:
        avisos.append("Sin publicaciones: revisar que la página exista o que Facebook no haya cambiado su diseño.")
    if muro:
        avisos.append("Facebook corta en ~18 publicaciones sin sesión: lo más antiguo que se vio es "
                      f"{mas_vieja}; antes de eso no se revisó.")
    if any(_cortado(x["texto"]) for x in posts):
        avisos.append("Alguna publicación quedó cortada en 'Ver más': abrir su enlace.")
    if any(not x["fecha"] for x in posts):
        avisos.append("Alguna publicación sin fecha legible: confirmar en su enlace.")
    return {"pagina": titulo, "url": url, "publicaciones": posts, "avisos": avisos, "leidas": leidas}


def _cortado(texto: str) -> bool:
    return texto.rstrip().endswith("Ver más")


def _inicio(texto: str) -> str:
    """Parte visible de un texto cortado: '#Gestión El … Ver más' -> '#Gestión El'."""
    return re.sub(r"\s*…?\s*Ver más$", "", texto.rstrip()).rstrip("… ").strip()


def _compacto(texto: str) -> str:
    return re.sub(r"\s+", "", texto)


def texto_de_og(og: str) -> str:
    """'22 mil reproducciones · 136 reacciones | 🐖 | #Texto ... | Agrocalidad Ecuador' -> texto."""
    partes = og.split(" | ")
    if len(partes) > 2:
        partes = partes[:-1]  # nombre de la página
    if re.search(r"reproducci|reacci|comentario", partes[0]):
        partes = partes[1:]
    return " | ".join(partes).strip()


def limpiar_texto(texto: str) -> str:
    t = re.sub(r"\s*Ver menos$", "", texto.strip())
    return re.sub(r"^\|\s*", "", t).strip()


async def _cerrar_aviso(pg) -> None:
    """Cierra la ventana "Ve más en Facebook" (iniciar sesión), que bloquea el scroll."""
    for c in await pg.locator('div[role="dialog"] [aria-label="Cerrar"]').all():
        try:
            await c.click(timeout=2000)
        except Exception:
            pass
    await pg.wait_for_timeout(500)


async def _desplegar(pg) -> None:
    """Clic en cada "Ver más" dentro de los mensajes (sin abrir enlaces)."""
    for btn in await pg.locator(_MSG).get_by_role("button", name="Ver más", exact=True).all():
        try:
            await btn.click(timeout=2000)
        except Exception:
            await _cerrar_aviso(pg)
    await pg.wait_for_timeout(800)


async def leer(pagina: str, desde: str | None = None, maximo: int = 10) -> dict:
    """Publicaciones recientes, de la más nueva a la más vieja; reintenta una vez si no carga."""
    maximo = max(1, min(maximo, 40))
    r = await _leer(pagina, desde, maximo)
    if not r["leidas"]:  # a veces Facebook no carga a la primera
        r = await _leer(pagina, desde, maximo)
    return r


PAGINAS_PLANAS: dict[str, str] = {}


def _indexar() -> None:
    PAGINAS_PLANAS.clear()
    for grupo in PAGINAS.values():
        for nombre, usuario in grupo.items():
            PAGINAS_PLANAS[nombre.lower()] = usuario


def _prueba() -> None:
    import asyncio
    assert fecha_de("Agro\n2 h\njueves, 17 de diciembre de 2026 a las 7:34 pm\n2 h") == "2026-12-17 19:34"
    assert fecha_de("lunes, 1 de diciembre de 2025 a las 12:05 a. m.") == "2025-12-01 00:05"
    assert fecha_de("sábado, 6 de junio de 2026 a las 12:30 pm") == "2026-06-06 12:30"
    assert fecha_de("2 h") is None
    assert _inicio("#GestiónAgrocalidad El … Ver más") == "#GestiónAgrocalidad El"
    assert limpiar_texto("| #Leche rica  Ver menos") == "#Leche rica"
    assert texto_de_og("22 mil reproducciones · 136 reacciones | 🐖 | #Prev\nSi viajas | Agrocalidad Ecuador") == "🐖 | #Prev\nSi viajas"
    assert limpiar_enlace("https://www.facebook.com/a/posts/pfbid0X?__cft__[0]=AZ&__tn__=R") == "https://www.facebook.com/a/posts/pfbid0X"
    assert limpiar_enlace("https://www.facebook.com/photo/?fbid=1&set=a.2&__cft__[0]=Z") == "https://www.facebook.com/photo/?fbid=1&set=a.2"
    pagina = sys.argv[2] if len(sys.argv) > 2 else "AgrocalidadEcuador"
    r = asyncio.run(_leer(pagina, None, 5))
    print(r["pagina"], r["avisos"])
    for x in r["publicaciones"]:
        print(x["fecha"], x["enlace"], "|", x["texto"][:120].replace("\n", " "))


_indexar()

if __name__ == "__main__" and "--prueba" in sys.argv:
    _prueba()
