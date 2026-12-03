"""Lo que muestra la vista en vivo de una sesion (front, Transcripciones), sacado
del texto que se va transcribiendo, sin IA (rapido y sin cupo):

- quienes tomaron la palabra ("tiene la palabra la diputada Poma"), con su
  nombre oficial y bancada si el apellido calza con un solo legislador;
- instituciones mencionadas (ministerios, superintendencias, siglas);
- el ultimo tramo de lo dicho, en parrafos cortos."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

# "Tiene la palabra la diputada Poma", "cedemos el uso de la palabra al señor embajador Orozco" (Senado, 11/11:
# antes solo se veia 1 orador en 3 horas), "Senadora Paz, tiene la palabra".
_VERBO = r"(?:tiene|tienen|le damos|le doy|damos|(?:le\s+)?(?:cedo|cedemos|concedo|concedemos|otorgo|otorgamos))"
_CARGO = (r"(congresista|diputad[oa]|senador[a]?|asambleísta|ministr[oa]|viceministr[oa]|doctor[a]?|embajador[a]?"
          r"|superintendente|alcalde(?:sa)?|gobernador[a]?|president[ea])")
_NOMBRE = r"([A-ZÁÉÍÓÚÑ][\wáéíóúñ]+(?:\s+(?:de\s+)?[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+){0,3})"
_PALABRA = re.compile(
    rf"(?i:{_VERBO}\s+(?:el\s+)?(?:uso\s+de\s+)?la\s+palabra[,]?\s+(?:a\s+|al\s+|el\s+|la\s+)?(?:señora?\s+|señor\s+)?){_CARGO}\s+{_NOMBRE}"
    rf"|(?i:{_CARGO})\s+{_NOMBRE},?\s+(?i:tiene\s+(?:usted\s+)?(?:el\s+uso\s+de\s+)?la\s+palabra)")
_INST = re.compile(r"\b((?:Ministerio|Superintendencia|Defensoría|Contraloría|Fiscalía|Procuraduría|Agencia|Instituto|Servicio)"
                   r"(?:\s+(?:de|del|de la|de los|para la|y)?\s*[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+){1,4})")
_SIGLA = re.compile(r"\b([A-ZÁÉÍÓÚÑ]{3,8})\b")
NO_SIGLAS = {"PRESIDENTE", "PRESIDENTA", "SEÑOR", "SEÑORA", "GRACIAS", "PERU", "PERÚ", "CONGRESO", "COMISION", "COMISIÓN",
             "VIVO", "ACTA", "VOTO", "VOTOS", "SALA", "BIEN", "TODOS", "PUNTO", "AGENDA", "ORDEN", "SESION", "SESIÓN"}


def _sin_tilde(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if not unicodedata.combining(c))


def _legislador(nombre: str, gente: list[dict]) -> dict | None:
    """El unico legislador cuyo apellido (antes de la coma) calza con alguna
    palabra del nombre dicho. Dos o mas candidatos: None (no se adivina)."""
    dichas = {w for w in re.findall(r"\w{4,}", _sin_tilde(nombre))}
    puntaje = Counter()
    for i, p in enumerate(gente):
        apellidos = set(re.findall(r"\w{4,}", _sin_tilde(p["nombre"].split(",")[0])))
        if dichas & apellidos:
            puntaje[i] = len(dichas & apellidos)
    if not puntaje:
        return None
    (mejor, n), *resto = puntaje.most_common(2) + [(None, 0)]
    return gente[mejor] if not resto or resto[0][1] < n else None


def palabra(texto: str, gente: list[dict], tope: int = 10) -> list[dict]:
    """Quienes tomaron la palabra, en orden y sin repetir seguidos; los ultimos `tope`."""
    out: list[dict] = []
    for m in _PALABRA.finditer(texto):
        cargo, dicho = (m[1] or m[3]).lower(), (m[2] or m[4]).strip()
        legislador = cargo.startswith(("congres", "diputad", "senador", "asamble"))
        p = _legislador(dicho, gente) if legislador else None
        x = {"nombre": p["nombre"] if p else dicho, "bancada": p.get("bancada") if p else None, "cargo": cargo,
             "pos": round(m.start() / max(len(texto), 1), 3)}
        if not out or out[-1]["nombre"] != x["nombre"]:
            out.append(x)
    return out[-tope:]


def entidades(texto: str, tope: int = 8) -> list[dict]:
    """Instituciones y siglas mencionadas, las mas frecuentes primero (siglas con 2+ menciones)."""
    c = Counter(m.strip() for m in _INST.findall(texto))
    c.update({s: n for s, n in Counter(_SIGLA.findall(texto)).items() if n >= 2 and s not in NO_SIGLAS})
    return [{"nombre": k, "n": n} for k, n in c.most_common(tope)]


def ultimo(texto: str, chars: int = 1400, por_parrafo: int = 320) -> list[str]:
    """El final de lo transcrito en parrafos cortos (cortando entre frases)."""
    cola = texto[-chars:]
    if len(texto) > chars:
        cola = cola[cola.find(". ") + 2:] if ". " in cola else cola
    pars, actual = [], ""
    for frase in re.split(r"(?<=[.!?])\s+", cola.strip()):
        actual = f"{actual} {frase}".strip()
        if len(actual) >= por_parrafo:
            pars.append(actual)
            actual = ""
    return pars + [actual] if actual else pars


if __name__ == "__main__":
    gente = [{"nombre": "Poma Rojas, Ayde", "bancada": "Perú Libre"}, {"nombre": "Flores Baldizano, Marco", "bancada": "APP"},
             {"nombre": "Flores Ruiz, Ana", "bancada": "FP"}]
    t = ("Tiene la palabra la diputada Ayde Poma. Gracias. Tiene la palabra el diputado Flores. "
         "Cedo la palabra al ministro Pérez. El Ministerio de Salud y la SUNAT, y otra vez la SUNAT.")
    ps = palabra(t, gente)
    assert [p["nombre"] for p in ps] == ["Poma Rojas, Ayde", "Flores", "Pérez"], ps  # "Flores" ambiguo: no se adivina
    assert ps[0]["bancada"] == "Perú Libre" and ps[2]["cargo"] == "ministro"
    t2 = "Le cedemos el uso de la palabra al señor embajador Orozco Zapata. Diputada Poma, tiene la palabra."
    assert [p["nombre"] for p in palabra(t2, gente)] == ["Orozco Zapata", "Poma Rojas, Ayde"], palabra(t2, gente)
    nombres = [e["nombre"] for e in entidades(t)]
    assert "SUNAT" in nombres and "Ministerio de Salud" in nombres, nombres
    assert ultimo("Uno. " * 400)[-1].endswith("Uno.")
    print("ok")
