"""MCP del Congreso (Perú) y la Asamblea (Ecuador) para las sesiones de Claude.

Las consultas son las de consultas/congreso.py (las mismas que usa el chat de
la página). Expediente PE en vivo desde el API del Congreso; lo demás sale de
las bases publicadas en la rama `datos`, que se bajan a un temporal y se
renuevan si tienen más de 30 minutos. Solo lectura.

    claude mcp add congreso -s project -- python -X utf8 scripts/mcp_congreso.py
    python -X utf8 scripts/mcp_congreso.py --prueba
"""
from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402

import core.db  # noqa: E402
from consultas import congreso as q, documentos  # noqa: E402
from core import legislativo  # noqa: E402
from core.tiempo import LIMA  # noqa: E402
from scraper.sync import PER_PAR_ID_ACTUAL  # noqa: E402

CACHE = Path(tempfile.gettempdir()) / "radar_mcp_congreso"
RAW = "https://raw.githubusercontent.com/nicosil02/Base_legislativa/datos/data"
FRESCO_MIN = 30
# archivo local <- archivo publicado. La parte "base" se llama proyectos.db para que
# congreso_live.agenda_preview (que abre db_path("proyectos.db")) lea la fresca.
BASES = {
    "proyectos.db": "proyectos.base.db.gz",
    "transcripciones.db": "proyectos.transcripciones.db.gz",
    "proyectos_ec.db": "proyectos_ec.db.gz",
}
_lock = threading.Lock()

# Las funciones del repo que abren bases por nombre leen las de CACHE, no las locales viejas.
_ruta: dict[str, Path] = {}  # la copia propia, si otra sesión tiene abierta la común
core.db.db_path = lambda nombre="proyectos.db": _ruta.get(nombre, CACHE / nombre)

mcp = MCPServer("congreso")


def _bajar(nombre: str) -> Path:
    with _lock:
        destino = _ruta.get(nombre, CACHE / nombre)
        if destino.exists() and time.time() - destino.stat().st_mtime < FRESCO_MIN * 60:
            return destino
        CACHE.mkdir(exist_ok=True)
        # con el pid: puede haber varias sesiones de Claude renovando a la vez
        gz = destino.with_suffix(f".{os.getpid()}.gz")
        for intento in range(3):
            urllib.request.urlretrieve(f"{RAW}/{BASES[nombre]}", gz)
            try:  # GitHub llegó a cortar descargas sin dar error
                tmp = destino.with_suffix(f".{os.getpid()}.tmp")
                with gzip.open(gz) as f, open(tmp, "wb") as s:
                    shutil.copyfileobj(f, s)
                break
            except (OSError, EOFError):
                if intento == 2:
                    raise
        gz.unlink(missing_ok=True)
        try:
            tmp.replace(destino)
        except PermissionError:  # Windows no reemplaza un archivo que otra sesión tiene abierto
            destino = _ruta[nombre] = CACHE / f"{os.getpid()}.{time.time_ns()}.{nombre}"
            tmp.replace(destino)
        for viejo in CACHE.iterdir():  # copias de sesiones que ya terminaron
            if viejo.name not in BASES and time.time() - viejo.stat().st_mtime > 86400:
                try:
                    viejo.unlink()
                except OSError:
                    pass
        return destino


@contextmanager
def _db(nombre: str):
    c = sqlite3.connect(f"file:{_bajar(nombre).as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        yield c
    finally:
        c.close()  # abierta, Windows no deja renovar el archivo


def _hoy() -> date:
    return datetime.now(LIMA).date()


@mcp.tool()
def buscar_pl(texto: str, pais: str = "PE", limite: int = 20) -> list[dict]:
    """Busca proyectos de ley por palabras del título o la sumilla (todas deben aparecer,
    sin importar tildes). pais: PE o EC. Devuelve los más recientes primero."""
    with _db("proyectos_ec.db" if pais.upper() == "EC" else "proyectos.db") as c:
        return q.buscar_pl(c, pais, texto, limite)


@mcp.tool()
def expediente_pe(numero: int, camara: str = "D", periodo: int = PER_PAR_ID_ACTUAL) -> dict:
    """Expediente EN VIVO de un PL del Perú desde el API del Congreso: datos generales,
    historial de estados con PDF, firmantes con bancada, acumulados y documentos de
    comisión. camara: D (Diputados), S (Senado), C (periodos unicamerales, antes de 2026)."""
    return q.expediente_pe(numero, camara, periodo) or {
        "error": f"No existe el PL {numero} ({camara}) en el periodo {periodo}"}


@mcp.tool()
def proyecto_ec(numero: str) -> dict:
    """Ficha de un proyecto de la Asamblea de Ecuador (número de trámite) con su historial,
    los documentos guardados (se leen con leer_documento) y los proyectos unificados con él.
    Ojo: el portal de la Asamblea se atrasa; la etapa real puede estar en noticias o
    transcripciones. En vivo, expediente_ec."""
    with _db("proyectos_ec.db") as c:
        r = q.proyecto_ec(c, numero)
    if not r:
        return {"error": f"No encontré el trámite {numero}"}
    if r["proyecto"].get("estado") == "EXTERNO":
        r["aviso"] = "Es anterior a 2025 y la base no tiene su ficha. Usa expediente_ec para verlo en el portal."
    return r


@mcp.tool()
def expediente_ec(numero: str) -> dict:
    """Ficha EN VIVO de un trámite de Ecuador, también de los anteriores a 2025. Junta la fase y los
    documentos del portal de la Asamblea (se leen con leer_documento) con las noticias y las
    sesiones transcritas del Pleno y comisiones que lo mencionan. Cada vínculo dice si es
    "seguro" o "posible" y por qué: lo "posible" hay que comprobarlo antes de usarlo. `aviso`
    señala si el portal va atrasado. Un mismo número puede traer varios proyectos, como el
    original y el texto unificado."""
    proyectos = q.expediente_ec(numero.strip()) if numero.strip() else []
    if not proyectos:
        return {"error": f"El portal no tiene el trámite {numero}"}
    with _db("proyectos.db") as noticias, _db("transcripciones.db") as tx:
        for p in proyectos:
            p["seguimiento"] = q.seguimiento_ec(noticias, tx, p)
    return {"numero": numero, "proyectos": proyectos}


@mcp.tool()
def noticias_ec(texto: str = "", desde: str | None = None, hasta: str | None = None, limite: int = 20) -> list[dict]:
    """Noticias sobre la Asamblea de Ecuador que recoge el sistema: boletines y redes de la
    Asamblea (oficial=true) y prensa que la nombra. `texto`: palabras del tema o número de
    trámite (todas deben aparecer). Fechas AAAA-MM-DD. Los boletines no llegan todos: que no
    haya uno no prueba que no exista."""
    with _db("proyectos.db") as c:
        return q.noticias_ec(c, texto, desde, hasta, limite)


@mcp.tool()
def leer_documento(url: str, buscar: str | None = None, archivo: str | None = None,
                   desde_caracter: int = 0, largo: int = 20000) -> dict:
    """Texto de un PDF o ZIP oficial de la Asamblea de Ecuador o del Congreso del Perú. Con
    `buscar` devuelve extractos con su página; sin él, un tramo (pagina con desde_caracter).
    Un ZIP sin más datos lista su contenido; con `archivo` lee ese PDF y con `buscar` busca en
    todos. Las páginas escaneadas pasan por OCR: si salen `paginas_pendientes`, el OCR sigue
    solo y hay que repetir la consulta para sumarlas."""
    return documentos.leer(url, buscar, archivo, desde_caracter, largo)


@mcp.tool()
def cambios_estado(pais: str = "PE", desde: str | None = None) -> list[dict]:
    """PL que cambiaron de estado o de comisión desde una fecha (AAAA-MM-DD, hora de Lima;
    por defecto ayer). pais: PE o EC."""
    pais = pais.upper()
    d = date.fromisoformat(desde) if desde else _hoy() - timedelta(days=1)
    with _db("proyectos_ec.db" if pais == "EC" else "proyectos.db") as c:
        return legislativo.PAISES[pais]["cambios"](c, datetime(d.year, d.month, d.day, tzinfo=LIMA))


@mcp.tool()
def agenda(pais: str = "PE", desde: str | None = None, hasta: str | None = None) -> list[dict]:
    """Sesiones convocadas (Pleno y comisiones) con su orden del día, entre dos fechas
    AAAA-MM-DD (por defecto hoy). pais: PE o EC."""
    pais = pais.upper()
    d = date.fromisoformat(desde) if desde else _hoy()
    h = date.fromisoformat(hasta) if hasta else d
    with _db("proyectos_ec.db" if pais == "EC" else "proyectos.db") as c:
        return legislativo.PAISES[pais]["agendas"](c, d, h)


@mcp.tool()
def sesiones_transcritas(fecha: str | None = None, hasta: str | None = None,
                         buscar: str | None = None) -> list[dict]:
    """Sesiones con transcripción (Plenos y comisiones de PE y EC) de un día AAAA-MM-DD
    (por defecto hoy) o hasta `hasta`. Con `buscar`, solo las que contienen esa frase, con extractos."""
    with _db("transcripciones.db") as c:
        return q.sesiones_transcritas(c, fecha or _hoy().isoformat(), hasta, buscar)


@mcp.tool()
def transcripcion(video_id: str, buscar: str | None = None, desde_caracter: int = 0,
                  largo: int = 20000) -> dict:
    """Texto de una sesión transcrita (video_id de sesiones_transcritas). Con `buscar`
    devuelve hasta 10 extractos con esa frase; sin él, un tramo del texto completo
    (pagina con desde_caracter)."""
    with _db("transcripciones.db") as c:
        return q.transcripcion(c, video_id, buscar, desde_caracter, largo) or {
            "error": f"No hay transcripción para {video_id}"}


def _prueba() -> None:
    """Toca cada herramienta con datos reales."""
    assert expediente_pe(498)["general"]["proyectoLey"].startswith("00498")
    print("buscar_pl PE:", len(buscar_pl("redes sociales menores")))
    print("buscar_pl EC:", len(buscar_pl("inteligencia artificial", "EC")))
    print("cambios PE:", len(cambios_estado("PE")), "| cambios EC:", len(cambios_estado("EC")))
    print("agenda PE:", len(agenda("PE")), "| agenda EC:", len(agenda("EC")))
    ayer = (_hoy() - timedelta(days=1)).isoformat()
    s = sesiones_transcritas(ayer)
    print("sesiones ayer:", len(s))
    if s:
        assert transcripcion(s[0]["video_id"], largo=100)["texto"]
    vivo = expediente_ec("419069")["proyectos"]
    print("expediente_ec 419069:", [(p["fase"], len(p["documentos"])) for p in vivo])
    assert any(p["documentos"] for p in vivo)
    for p in vivo:
        print("  ", p["fase"], "|", p["seguimiento"].get("aviso"))
    assert "error" in expediente_ec("999999999")
    print("noticias_ec:", len(noticias_ec("codigo monetario")))
    ec = proyecto_ec("484173")
    print("documentos EC 484173:", len(ec["documentos"]))
    print("leer_documento:", leer_documento(ec["documentos"][0]["url"], largo=100))
    assert "error" in leer_documento("https://example.com/a.pdf")
    os.utime(CACHE / "proyectos_ec.db", (0, 0))  # vencida: tiene que poder renovarse tras usarla
    assert proyecto_ec("484173")["proyecto"]
    assert time.time() - (CACHE / "proyectos_ec.db").stat().st_mtime < 300, "no se renovó"


if __name__ == "__main__":
    if "--prueba" in sys.argv:
        _prueba()
    else:
        threading.Thread(target=lambda: [_bajar(n) for n in BASES], daemon=True).start()
        mcp.run()
