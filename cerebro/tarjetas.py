"""La respuesta del cerebro en tarjetas (como Dapper Chat): una frase arriba y
una tarjeta por proyecto, sesion o norma, cada una con su enlace.

El grafo escribe en un formato fijo (FORMATO) y aqui se lee. El enlace de cada
tarjeta NUNCA lo escribe el modelo: se busca el documento en el cerebro por su
titulo y solo se pone si se parece lo suficiente. Si el modelo no respeta el
formato, sale el texto tal cual (sin tarjetas)."""
from __future__ import annotations

import re
import unicodedata

FORMATO = """Responde en español simple y directo, sin saludo. No uses los dos puntos como conector salvo en las
viñetas. Si la información no está, dilo en vez de suponer. Usa EXACTAMENTE este formato:

RESUMEN: una o dos frases con la respuesta.

### Título corto del proyecto, sesión, norma o hecho | Etiqueta de 1 a 3 palabras (ej. Comisión de Salud, Pleno, SBS)
- Palabra clave: una frase con el dato (ej. Estado, Votación, Plazo, Quién, Riesgo)
- Palabra clave: otra frase
Fuente: título exacto del documento en que te basas

Entre 1 y 4 bloques ###, solo con hechos que estén en los documentos."""

UMBRAL = 0.6  # parte de las palabras de la fuente (o del titulo) que deben coincidir para enlazar


def leer(texto: str) -> tuple[str, list[dict]]:
    """(intro, tarjetas). Sin bloques ### validos: (texto completo, [])."""
    texto = re.split(r"(?im)^\s*#*\s*(?:References|Referencias)\s*$", texto)[0]  # la lista que agrega LightRAG
    bloques = re.split(r"^\s*#{2,4}\s+", texto, flags=re.M)
    cabeza = bloques[0]
    m = re.search(r"RESUMEN\s*:\s*(.+?)(?:\n\s*\n|$)", cabeza, flags=re.S | re.I)
    intro = (m[1] if m else cabeza).strip()
    tarjetas = []
    for b in bloques[1:]:
        lineas = [x.strip() for x in b.strip().splitlines() if x.strip()]
        if not lineas:
            continue
        titulo, _, etiqueta = lineas[0].partition("|")
        puntos, fuente = [], ""
        for x in lineas[1:]:
            if re.match(r"(?i)fuentes?\s*:", x):
                fuente = x.split(":", 1)[1].strip()
            elif x[:1] in "-*•":
                clave, sep, resto = x.lstrip("-*• ").partition(":")
                puntos.append({"clave": clave.strip(), "texto": resto.strip()} if sep and len(clave) <= 25
                              else {"clave": "", "texto": x.lstrip("-*• ").strip()})
        if puntos:
            tarjetas.append({"titulo": titulo.strip(" *"), "etiqueta": etiqueta.strip(" *"), "puntos": puntos, "fuente": fuente})
    if not tarjetas:
        return re.sub(r"(?im)^\s*RESUMEN\s*:\s*", "", texto).strip(), []
    return intro, tarjetas


def _palabras(t: str) -> set[str]:
    t = unicodedata.normalize("NFD", t.lower())
    return {w for w in re.findall(r"[a-z0-9]{4,}", "".join(c for c in t if not unicodedata.combining(c)))}


def coincide(fuente: str, titulo: str) -> float:
    """0-1: cuanto del texto mas corto aparece en el otro (por palabras)."""
    a, b = _palabras(fuente), _palabras(titulo)
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _fechas(t: str) -> set[str]:
    """Fechas ISO citadas en un texto (dd/mm/aaaa o aaaa-mm-dd)."""
    iso = set(re.findall(r"\b(20\d\d-\d\d-\d\d)\b", t))
    iso |= {f"{a}-{int(m):02d}-{int(d):02d}" for d, m, a in re.findall(r"\b(\d{1,2})/(\d{1,2})/(20\d\d)\b", t)}
    return iso


def enlazar(tarjetas: list[dict], buscar) -> list[dict]:
    """A cada tarjeta le pone el documento del cerebro cuyo TITULO coincide con
    la fuente que cito el modelo. buscar(texto) -> [{titulo, url, tipo, fecha}].
    Por palabras y no por parecido de significado: el 2/12 el parecido enlazaba
    una resolucion de RENIEC con una del MINSA."""
    for t in tarjetas:
        ref = t["fuente"] or t["titulo"]
        fechas = _fechas(ref)  # sesiones de la misma comision se llaman igual: la fecha decide
        docs = [(coincide(ref, d.get("titulo") or ""), d) for d in buscar(ref)
                if d.get("url") and (not fechas or str(d.get("fecha") or "")[:10] in fechas)]
        nota, d = max(docs, key=lambda x: x[0], default=(0, None))
        if d and nota >= UMBRAL:
            t["doc"] = {"titulo": d["titulo"], "url": d["url"], "tipo": d["tipo"], "fecha": d.get("fecha")}
    return tarjetas


if __name__ == "__main__":
    ejemplo = """RESUMEN: Hubo dos novedades sobre biometría.

### PL 780 salud mental digital | Comisión de Inclusión
- Estado: pidió a la Junta decretar el estudio
- Quién: la comisión por unanimidad
Fuente: Inclusión Social sesión 1/12

### Sin puntos | nada

### References
- [1] doc
"""
    intro, ts = leer(ejemplo)
    assert intro == "Hubo dos novedades sobre biometría." and len(ts) == 1, (intro, ts)
    assert ts[0]["etiqueta"] == "Comisión de Inclusión" and ts[0]["puntos"][0] == {"clave": "Estado", "texto": "pidió a la Junta decretar el estudio"}
    assert leer("Solo texto suelto.") == ("Solo texto suelto.", [])
    falso = lambda q: [{"titulo": "Comisión de Inclusión Social, sesión del 1/12", "url": "https://x", "tipo": "sesion"},
                       {"titulo": "Resolución Ministerial MINSA", "url": "https://y", "tipo": "noticia"}]
    assert enlazar(ts, falso)[0]["doc"]["url"] == "https://x"
    assert "doc" not in enlazar([{"titulo": "otra cosa", "fuente": "", "puntos": []}], falso)[0]
    otra_fecha = lambda q: [{"titulo": "Comisión de Inclusión Social, sesión", "url": "https://x", "tipo": "sesion", "fecha": "2026-10-01"}]
    assert "doc" not in enlazar([{"titulo": "", "fuente": "Comisión de Inclusión Social, 01/11/2026", "puntos": []}], otra_fecha)[0]
    print("ok")
