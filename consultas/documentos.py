"""Lectura de documentos oficiales (PDF o ZIP) para el MCP del Congreso.

El texto sale del propio PDF. Las paginas escaneadas pasan por PaddleOCR en un
proceso aparte, porque Paddle imprime en stdout y romperia el protocolo del MCP.
Ese proceso sigue solo hasta terminar el documento y guarda pagina por pagina,
asi que una lectura repetida no vuelve a hacer OCR.

    python -X utf8 -m consultas.documentos               # chequeo
    python -X utf8 -m consultas.documentos ocr   # lo que lanza leer(): vacia la cola
"""
from __future__ import annotations

import bisect
import functools
import hashlib
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit

from consultas.congreso import plano

ROOT = Path(__file__).resolve().parents[1]
BAJADOS = Path(tempfile.gettempdir()) / "radar_mcp_documentos"
COLA = BAJADOS / "cola"  # <sha del PDF>.pdf
OCR_DB = Path.home() / ".cache" / "radar_mcp_congreso" / "ocr.db"
SITIOS = (".asambleanacional.gob.ec", ".congreso.gob.pe")
MAX_BYTES = 300_000_000  # del archivo bajado, y de cada PDF dentro de un ZIP
MIN_TEXTO = 40           # con menos, la pagina no tiene texto propio
_proceso: subprocess.Popen | None = None  # uno solo: varios OCR a la vez se estorban


def _bajar(url: str) -> bytes:
    u = urlsplit(url)
    if u.scheme != "https" or not (u.hostname or "").endswith(SITIOS):
        raise ValueError("Solo leo documentos por https de asambleanacional.gob.ec o congreso.gob.pe")
    BAJADOS.mkdir(exist_ok=True)
    copia = BAJADOS / (hashlib.sha256(url.encode()).hexdigest()[:32] + ".bin")
    if copia.exists() and time.time() - copia.stat().st_mtime < 86400:
        return copia.read_bytes()
    for viejo in BAJADOS.iterdir():
        if viejo.is_file() and time.time() - viejo.stat().st_mtime > 7 * 86400:
            viejo.unlink(missing_ok=True)
    req = urllib.request.Request(quote(url, safe=":/?&=%#+,~()"), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        crudo = r.read(MAX_BYTES + 1)
    if len(crudo) > MAX_BYTES:
        raise ValueError("El archivo pasa de 300 MB")
    if not crudo.startswith((b"%PDF", b"PK")):
        raise ValueError("El enlace no devolvió un PDF ni un ZIP")
    tmp = copia.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(crudo)
    tmp.replace(copia)
    return crudo


# ------------------------------------------------------------------------- OCR
def _ocr_db() -> sqlite3.Connection:
    OCR_DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(OCR_DB, timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS ocr (sha TEXT, pagina INTEGER, texto TEXT, PRIMARY KEY (sha, pagina))")
    return c


def _ocr_guardado(sha: str) -> dict[int, str]:
    c = _ocr_db()
    try:
        return dict(c.execute("SELECT pagina, texto FROM ocr WHERE sha = ?", (sha,)).fetchall())
    finally:
        c.close()


def _escaneada(pagina) -> bool:
    """Sin texto pero con algo que leer. Una tabla vacia tiene unas pocas lineas y
    ninguna imagen; el texto convertido en curvas, muchisimos trazos."""
    return bool(pagina.get_images()) or len(pagina.get_drawings()) > 100


@functools.lru_cache(maxsize=12)
def _leidas(crudo: bytes) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """Texto por pagina y los numeros de las paginas escaneadas."""
    import pymupdf
    with pymupdf.open(stream=crudo, filetype="pdf") as d:
        textos = [unicodedata.normalize("NFC", p.get_text()) for p in d]
        return tuple(textos), tuple(i for i, p in enumerate(d, 1)
                                    if len(textos[i - 1].strip()) < MIN_TEXTO and _escaneada(p))


def _paginas(crudo: bytes) -> tuple[list[str], list[int]]:
    textos, escaneadas = _leidas(crudo)
    return list(textos), list(escaneadas)


def _vaciar_cola() -> None:
    """Corre en su propio proceso. Una pagina que falla no se guarda: queda pendiente."""
    import numpy as np
    import pymupdf

    from noticias.registro_oficial_ec import _paddle_ocr
    c = _ocr_db()
    while pdfs := sorted(COLA.glob("*.pdf"), key=lambda f: f.stat().st_mtime):
        crudo = pdfs[0].read_bytes()
        sha = hashlib.sha256(crudo).hexdigest()
        hechas = _ocr_guardado(sha)
        with pymupdf.open(stream=crudo, filetype="pdf") as d:
            for n in _paginas(crudo)[1]:
                if n in hechas:
                    continue
                try:
                    pix = d[n - 1].get_pixmap(dpi=200, colorspace=pymupdf.csRGB, alpha=False)
                    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
                    texto = "\n".join(t for r in _paddle_ocr().predict(img) for t in r["rec_texts"])
                except Exception as e:
                    print(f"[ocr] pagina {n}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                    continue
                c.execute("INSERT OR REPLACE INTO ocr VALUES (?, ?, ?)", (sha, n, unicodedata.normalize("NFC", texto)))
                c.commit()
        pdfs[0].unlink(missing_ok=True)
    c.close()


def _faltan(crudo: bytes, escaneadas: list[int]) -> bool:
    hechas = _ocr_guardado(hashlib.sha256(crudo).hexdigest())
    return any(n not in hechas for n in escaneadas)


def _pedir_ocr(crudos: list[bytes], hasta: float) -> None:
    """Pone en cola los PDF con paginas escaneadas sin leer y espera hasta `hasta` (time.monotonic)."""
    global _proceso
    pend = [(c, e) for c in crudos if (e := _paginas(c)[1]) and _faltan(c, e)]
    if not pend:
        return
    COLA.mkdir(parents=True, exist_ok=True)
    for crudo, _ in pend:
        f = COLA / f"{hashlib.sha256(crudo).hexdigest()}.pdf"
        if not f.exists():
            tmp = f.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(crudo)
            tmp.replace(f)
    if _proceso is None or _proceso.poll() is not None:
        with open(BAJADOS / "ocr.log", "wb") as log:
            _proceso = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "consultas.documentos", "ocr"],
                                        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
    while _proceso.poll() is None and time.monotonic() < hasta and any(_faltan(*x) for x in pend):
        time.sleep(0.5)


# ---------------------------------------------------------------------- lectura
def buscar_en_paginas(paginas: list[str], frase: str, maximo: int = 10, ancho: int = 700) -> list[dict]:
    """[{pagina, texto}] alrededor de cada aparicion, aunque la frase se corte entre lineas o paginas."""
    limpias = [" ".join(p.split()) + " " for p in paginas]
    inicios, total = [], 0
    for p in limpias:
        inicios.append(total)
        total += len(p)
    texto, q = "".join(limpias), " ".join(plano(frase).split())
    # letra por letra, para que las posiciones coincidan con las del texto original
    llano = texto.translate({ord(ch): (plano(ch) or " ")[0] for ch in set(texto)})
    out, i = [], llano.find(q) if q else -1
    while i >= 0 and len(out) < maximo:
        out.append({"pagina": bisect.bisect_right(inicios, i), "texto": texto[max(0, i - ancho):i + len(q) + ancho]})
        i = llano.find(q, i + len(q) + ancho)
    return out


def _leer_pdf(crudo: bytes, buscar: str | None, desde: int, largo: int) -> dict:
    paginas, escaneadas = _paginas(crudo)
    hechas = _ocr_guardado(hashlib.sha256(crudo).hexdigest()) if escaneadas else {}
    for n in escaneadas:
        paginas[n - 1] = hechas.get(n, paginas[n - 1])
    faltan = [n for n in escaneadas if n not in hechas]
    texto = "\n".join(paginas)
    out = {"paginas": len(paginas), "caracteres": len(texto)}
    if hechas:
        out["paginas_leidas_con_ocr"] = sorted(hechas)
    if faltan:
        out["paginas_pendientes"] = faltan
        if _proceso is not None and _proceso.poll() is None:
            out["aviso"] = (f"Faltan {len(faltan)} páginas escaneadas; el OCR sigue solo. Repite la consulta para "
                            "sumarlas. Que una frase no aparezca todavía no prueba que no esté.")
        else:
            log = BAJADOS / "ocr.log"
            out["aviso"] = (f"El OCR no pudo leer {len(faltan)} páginas. "
                            + (log.read_text(encoding="utf-8", errors="replace")[-400:] if log.exists() else ""))
    if buscar:
        return {**out, "extractos": buscar_en_paginas(paginas, buscar)}
    fin = desde + largo
    return {**out, "texto": texto[desde:fin], "siguiente": fin if fin < len(texto) else None}


def leer(url: str, buscar: str | None = None, archivo: str | None = None, desde: int = 0,
         largo: int = 20000, espera: float = 45) -> dict:
    hasta = time.monotonic() + espera
    try:
        crudo = _bajar(url)
    except ValueError as e:
        return {"error": str(e)}
    if crudo.startswith(b"%PDF"):
        _pedir_ocr([crudo], hasta)
        return _leer_pdf(crudo, buscar, desde, largo)

    with zipfile.ZipFile(io.BytesIO(crudo)) as z:
        dentro = [i for i in z.infolist() if not i.is_dir()]
        lista = [{"archivo": i.filename, "kb": round(i.file_size / 1024)} for i in dentro]
        pdfs = [i for i in dentro if i.filename.lower().endswith(".pdf") and i.file_size <= MAX_BYTES]
        if archivo:
            pdfs = [i for i in pdfs if i.filename == archivo] or [i for i in pdfs if plano(archivo) in plano(i.filename)]
            if len(pdfs) != 1:
                return {"error": f"'{archivo}' coincide con {len(pdfs)} PDF del ZIP", "contenido": lista}
            crudo = z.read(pdfs[0])
            _pedir_ocr([crudo], hasta)
            return {"archivo": pdfs[0].filename, **_leer_pdf(crudo, buscar, desde, largo)}
        if not buscar:
            return {"zip": True, "contenido": lista, "aviso": "Usa `archivo` para leer uno o `buscar` para todos los PDF."}
        out, otros = [], [i.filename for i in dentro if i not in pdfs]
        buenos = {}
        for i in pdfs:
            try:
                crudo = z.read(i)
                _paginas(crudo)
                buenos[i.filename] = crudo
            except Exception as e:
                out.append({"archivo": i.filename, "error": f"{type(e).__name__}: {e}"})
        _pedir_ocr(list(buenos.values()), hasta)
        for nombre, crudo in buenos.items():
            r = _leer_pdf(crudo, buscar, 0, 0)
            if r.get("extractos") or r.get("paginas_pendientes"):
                out.append({"archivo": nombre, **r})
        return {"zip": True, "pdf_revisados": len(pdfs), "resultados": out, **({"no_leidos": otros} if otros else {})}


def _chequeo() -> None:
    pags = ["La biometría no será", "prueba suficiente", "x"]
    r = buscar_en_paginas(pags, "sera PRUEBA", ancho=3)
    assert r[0]["pagina"] == 1 and "será prueba" in r[0]["texto"], r
    assert buscar_en_paginas(pags, "suficiente")[0]["pagina"] == 2
    assert buscar_en_paginas(pags, "nada") == []
    assert "ﬁrma biométrica" in buscar_en_paginas(["ﬁrma biome\u0301trica".replace("e\u0301", "é")], "biometrica")[0]["texto"]
    for malo in ("https://example.com/a.pdf", "http://www.congreso.gob.pe/a.pdf", "https://malasambleanacional.gob.ec/a.pdf"):
        assert "error" in leer(malo), malo
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:2] == ["ocr"]:
        _vaciar_cola()
    else:
        _chequeo()
