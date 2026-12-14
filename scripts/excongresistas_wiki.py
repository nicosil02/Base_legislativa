"""Baja de Wikipedia quienes fueron congresistas del Peru desde 2000 y los guarda
en data/excongresistas_pe.json ([{nombre, periodo}]). Se corre a mano: la lista
no cambia hasta el proximo Congreso.

Fuentes: los anexos "Congresistas del departamento de X" (y de Lima y el Callao),
que traen una tabla por periodo, y la pagina del periodo 2000-2001, que fue de
distrito unico nacional y no aparece por departamento.

    python -X utf8 scripts/excongresistas_wiki.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import time

import requests

API = "https://es.wikipedia.org/w/api.php"
UA = {"User-Agent": "radar-legislativo/1.0 (investigacion)"}
SALIDA = Path(__file__).resolve().parent.parent / "data" / "excongresistas_pe.json"
# "== [[...|Congreso de 2001 a 2006]] ==" o "Congreso de 2020 a 2021"
_SECCION = re.compile(r"^==+\s*(.*?)\s*==+\s*$", re.M)
_PERIODO = re.compile(r"(20\d\d)\D{1,6}(20\d\d)")
_ENLACE = re.compile(r"\[\[([^\]|#]+)(?:\|([^\]]+))?\]\]")


def _get(params: dict) -> dict:
    for espera in (0, 30, 90, 180):  # Wikipedia responde 429 si se le pide seguido
        time.sleep(espera)
        r = requests.get(API, params={**params, "format": "json", "formatversion": 2}, headers=UA, timeout=120)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
    r.raise_for_status()


def _wikitextos(titulos: list[str]) -> dict[str, str]:
    """Todas las paginas en una sola consulta: de a una, Wikipedia corta con 429."""
    j = _get({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main", "titles": "|".join(titulos)})
    return {pg["title"]: pg["revisions"][0]["slots"]["main"]["content"] for pg in j["query"]["pages"] if "revisions" in pg}


def _anexos() -> list[str]:
    j = _get({"action": "query", "list": "prefixsearch", "pssearch": "Anexo:Congresistas de", "pslimit": 100})
    return [x["title"] for x in j["query"]["prefixsearch"]
            if "departamento" in x["title"] or "provincia" in x["title"]]


def _persona(fila: str) -> str | None:
    """El primer enlace de la fila que no es imagen ni partido: la persona."""
    for destino, texto in _ENLACE.findall(fila):
        if destino.startswith(("Archivo:", "File:", "Imagen:")):
            continue
        nombre = (texto or destino).strip()
        return nombre if len(nombre.split()) >= 2 else None
    return None


def de_tabla(wikitexto: str, periodo: str) -> list[dict]:
    """Personas de las tablas de un trozo de wikitexto (filas separadas por |-)."""
    out = []
    for tabla in re.findall(r"\{\|.*?\n\|\}", wikitexto, re.S):
        for fila in tabla.split("\n|-")[1:]:
            celdas = [c for c in fila.split("\n|") if c.strip()][:3]  # la persona va en las primeras celdas
            p = _persona("\n|".join(celdas))
            if p:
                out.append({"nombre": p, "periodo": periodo})
    return out


def por_periodo(wikitexto: str, desde: int = 2000) -> list[dict]:
    out = []
    partes = _SECCION.split(wikitexto)  # [antes, titulo1, cuerpo1, titulo2, cuerpo2, ...]
    for titulo, cuerpo in zip(partes[1::2], partes[2::2]):
        m = _PERIODO.search(titulo)
        if m and int(m.group(1)) >= desde:
            out += de_tabla(cuerpo, f"{m.group(1)}-{m.group(2)}")
    return out


def main() -> None:
    periodo_2000 = "Periodo parlamentario 2000-2001 del Congreso de la República del Perú"
    textos = _wikitextos(_anexos() + [periodo_2000])
    filas = de_tabla(textos.pop(periodo_2000), "2000-2001")
    for t, w in textos.items():
        filas += por_periodo(w)
        print(t, len(filas))
    unicas = sorted({(f["nombre"], f["periodo"]) for f in filas})
    SALIDA.write_text(json.dumps([{"nombre": n, "periodo": p} for n, p in unicas], ensure_ascii=False, indent=0), encoding="utf-8")
    print(len(unicas), "filas en", SALIDA)


if __name__ == "__main__":
    main()
