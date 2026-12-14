"""Baja del JNE (Plataforma Electoral, API abierta sin captcha) la hoja de vida EG 2026
de los 190 legisladores y guarda en data/hojas_vida_pe.json, por id de integrantes():
organizacion, cargos de eleccion, cargos partidarios, renuncias a partidos, estudios
universitarios y de posgrado y experiencia laboral. No guarda DNI, bienes ni ingresos.

El JNE no publica sin captcha si alguien postulo como afiliado o invitado: eso no esta.
Se corre a mano (tarda ~15 min, cada consulta demora ~10 s):

    python -X utf8 scripts/hojas_vida_jne.py --cache ruta/a/una/carpeta
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

API = "https://apiplataformaelectoral3.jne.gob.pe/api/v1"
H = {"User-Agent": "Mozilla/5.0", "Origin": "https://plataformaelectoral.jne.gob.pe",
     "Referer": "https://plataformaelectoral.jne.gob.pe/"}
RAIZ = Path(__file__).resolve().parent.parent
SALIDA = RAIZ / "data" / "hojas_vida_pe.json"
PROCESO = 124  # Elecciones Generales 2026 (GET /expediente/proceso-electoral)
CACHE: Path | None = None
TIPOS = {"diputados": [15], "senado": [20, 21]}  # 20 y 21: Senado distrito unico y multiple


def _pedir(ruta: str, cuerpo: dict | None = None) -> dict:
    """Con CACHE (argumento --cache DIR) guarda cada respuesta: si el JNE corta a
    mitad (pasa con varias consultas seguidas), la siguiente corrida sigue desde ahi."""
    archivo = CACHE / (hashlib.md5(("/api/v1" + ruta + json.dumps(cuerpo)).encode()).hexdigest() + ".json") if CACHE else None
    if archivo and archivo.exists():
        return json.loads(archivo.read_text(encoding="utf-8"))
    for espera in (0, 20, 60, 120):
        time.sleep(espera)
        try:
            r = (requests.post(API + ruta, json=cuerpo, headers=H, timeout=120) if cuerpo
                 else requests.get(API + ruta, headers=H, timeout=120))
            r.raise_for_status()
            break
        except requests.RequestException as e:
            print("reintento", ruta, e.__class__.__name__, file=sys.stderr)
    else:
        raise RuntimeError(f"el JNE no responde: {ruta}")
    if archivo:
        archivo.write_text(r.text, encoding="utf-8")
    return r.json()


def _norm(s: str | None) -> list[str]:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z ]", " ", s).split()


def _candidatos(partidos: set[str]) -> dict[str, list[dict]]:
    out = {}
    for camara, tipos in TIPOS.items():
        listas = []
        for t in tipos:
            todas = _pedir("/candidato/listas", {"pageSize": 0, "skip": 0, "sortField": "", "sortDir": "",
                                                 "filter": {"idProcesoElectoral": PROCESO, "idTipoEleccion": t}})["data"]
            listas += [x for x in todas if x["txEstadoLista"] == "INSCRITO"
                       and any(p in " ".join(_norm(x["txOrganizacionPolitica"])) for p in partidos)]
        with ThreadPoolExecutor(3) as ex:
            detalles = ex.map(lambda x: _pedir("/expediente/detalle?CodExpedienteExt=" + x["txCodExpedienteExt"]), listas)
        out[camara] = [c for d in detalles for c in d.get("expedienteCandidato") or []]
        print(camara, len(listas), "listas,", len(out[camara]), "candidatos", file=sys.stderr)
    return out


def _el_candidato(p: dict, pool: list[dict]) -> dict | None:
    """Por apellidos y la inicial del nombre; con apellido compuesto, que esten todas sus palabras."""
    ap, nom = (p["nombre"].split(",", 1) + [""])[:2]
    ap, nom = _norm(ap), _norm(nom)
    clave = lambda c: _norm(c["txApellidoPaterno"]) + _norm(c["txApellidoMaterno"])  # noqa: E731
    for regla in (lambda c: clave(c) == ap and _norm(c["txNombres"])[:1] == nom[:1],
                  lambda c: clave(c) == ap,
                  lambda c: set(ap) <= set(clave(c)) and set(nom[:1]) <= set(_norm(c["txNombres"]))):
        hay = {c["txDocumentoIdentidad"]: c for c in pool if regla(c)}
        if hay:
            return next(iter(hay.values())) if len(hay) == 1 else None
    return None


def _anios(a, b) -> str:
    b = "actualidad" if (b or "").upper().startswith("HASTA") else b
    # sin año de inicio, "hasta la actualidad" no dice nada (y confunde: parece vigente)
    return f"{a}-{b}" if a and b else (a or "")


def resumen(hv: dict, organizacion: str) -> dict:
    tray = hv.get("trayectoria") or {}
    edu = hv.get("formacionAcademica") or {}
    return {
        "organizacion": organizacion,
        "cargos_eleccion": [{"cargo": e["cargoEleccion"], "anios": _anios(e.get("anioCargoElecDesde"), e.get("anioCargoElecHasta")),
                             "partido": e.get("orgPolCargoElec")} for e in tray.get("cargoEleccion") or [] if e.get("cargoEleccion")],
        "cargos_partidarios": [{"cargo": e["cargoPartidario"], "anios": _anios(e.get("anioCargoPartiDesde"), e.get("anioCargoPartiHasta")),
                                "partido": e.get("orgPolCargoPartidario")} for e in tray.get("cargoPartidario") or [] if e.get("cargoPartidario")],
        "renuncias": [{"partido": r.get("orgPolRenunciaOp"), "anio": r.get("anioRenunciaOp")}
                      for r in hv.get("renunciaEfectuada") or [] if r.get("orgPolRenunciaOp")],
        "estudios": [f"{e['carreraUni']} ({e['universidad']})" for e in edu.get("educacionUniversitaria") or [] if e.get("carreraUni")]
                    + [f"{e['txEspecialidadPosgrado']} ({e['txCenEstudioPosgrado']})" for e in edu.get("educacionPosgrado") or []
                       if e.get("txEspecialidadPosgrado")],
        "trabajo": [{"lugar": e.get("centroTrabajo"), "puesto": e.get("ocupacionProfesion"),
                     "anios": _anios(e.get("anioTrabajoDesde"), e.get("anioTrabajoHasta"))}
                    for e in hv.get("experienciaLaboral") or [] if e.get("centroTrabajo")][:5],
    }


def main() -> None:
    global CACHE
    if "--cache" in sys.argv:
        CACHE = Path(sys.argv[sys.argv.index("--cache") + 1])
        CACHE.mkdir(parents=True, exist_ok=True)
    gente = [x for x in json.loads((RAIZ / "data" / "integrantes.json").read_text(encoding="utf-8")) if x["pais"] == "PE"]
    candidatos = _candidatos({" ".join(_norm(x["bancada"])) for x in gente})
    elegidos = {p["id"]: _el_candidato(p, candidatos[p["camara"]]) for p in gente}
    sin = [i for i, c in elegidos.items() if c is None]
    con = {i: c for i, c in elegidos.items() if c}
    with ThreadPoolExecutor(3) as ex:
        hojas = dict(zip(con, ex.map(lambda c: _pedir("/candidato/hoja-vida?IdHojaVida=" + c["txGuigHojaVida"]), con.values())))
    out = {i: resumen(hojas[i] or {}, c["txOrganizacionPolitica"]) for i, c in con.items()}
    SALIDA.write_text(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    print(len(out), "hojas de vida en", SALIDA, "· sin coincidencia unica:", sin, file=sys.stderr)


if __name__ == "__main__":
    main()
