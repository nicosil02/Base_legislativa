"""La respuesta del cerebro en tarjetas (como Dapper Chat): una frase arriba y
una tarjeta por proyecto, sesion o norma, cada una con su enlace.

Se buscan los documentos mas cercanos en todo el cerebro (busqueda hibrida,
al dia), van numerados al modelo y cada tarjeta cita su numero: el enlace
sale de ese documento, nunca lo escribe el modelo. El grafo (LightRAG) no
sirve aqui: el 2/12 tenia 1.336 de 43.964 documentos y no veia la semana."""
from __future__ import annotations

import re

FORMATO = """Responde en español simple y directo, sin saludo. No uses los dos puntos como conector salvo en las
viñetas. Usa solo los DOCUMENTOS de abajo; si no responden la pregunta, dilo en el resumen en vez de suponer.
Usa EXACTAMENTE este formato:

RESUMEN: una o dos frases con la respuesta.

### Título corto del proyecto, sesión, norma o hecho | Etiqueta de 1 a 3 palabras (ej. Comisión de Salud, Pleno, SBS)
- Palabra clave: una frase con el dato (ej. Estado, Votación, Plazo, Quién, Riesgo)
- Palabra clave: otra frase
Fuente: [número del documento en que te basas]

Entre 1 y 4 bloques ###, solo con hechos que estén en los documentos."""

ETIQUETA = {"pl": "Proyecto de ley", "noticia": "Noticia", "sesion": "Sesión", "alerta": "Alerta enviada"}

# La pregunta entera diluye la busqueda ("¿Qué proyectos sobre agroquímicos avanzaron...?" traia
# noticias de agro en general); con estas palabras fuera queda el tema.
VACIAS = set("""qué que cual cuál cuales cuáles como cómo quien quién quienes quiénes cuando cuándo donde dónde hay hubo
se sobre en y o de del la las los el lo un una unos unas al a con por para su sus esta este estos estas esa ese
semana hoy ayer mes dia día dias días ultimo último ultima última ultimos últimos ultimas últimas reciente recientes
paso pasó pasaron dijo dijeron avanzo avanzó avanzaron dicen dice hizo hicieron han ha fue fueron tema temas
proyecto proyectos ley leyes novedades novedad algo nuevo nueva me nos le les mi""".split())
PAISES = {"peru": "PE", "perú": "PE", "ecuador": "EC"}


def consulta(pregunta: str) -> tuple[str, str | None]:
    """(palabras del tema, pais si nombra uno solo). Sin nada util: la pregunta tal cual."""
    ws = re.findall(r"[\wáéíóúñü]+", pregunta.lower())
    paises = {PAISES[w] for w in ws if w in PAISES}
    tema = " ".join(w for w in ws if w not in VACIAS and w not in PAISES)
    return tema or pregunta, paises.pop() if len(paises) == 1 else None


def prompt(pregunta: str, docs: list[dict], hoy: str) -> str:
    """docs: [{tipo, pais, fecha, titulo, texto}] en el orden en que se citan ([1] es el primero)."""
    bloques = [f"[{i}] {ETIQUETA.get(d['tipo'], d['tipo'])} · {d.get('pais') or ''} · {d.get('fecha') or 's/f'} · {d.get('titulo') or ''}\n"
               f"{(d.get('texto') or '')[:900]}" for i, d in enumerate(docs, 1)]
    return f"{FORMATO}\n\nHoy es {hoy}.\n\nPREGUNTA: {pregunta}\n\nDOCUMENTOS:\n\n" + "\n\n".join(bloques)


def citar(tarjetas: list[dict], docs: list[dict]) -> list[dict]:
    """La tarjeta que cita [n] se enlaza al documento n (si tiene url)."""
    for t in tarjetas:
        m = re.search(r"\[(\d+)\]", t["fuente"])
        d = docs[int(m[1]) - 1] if m and 0 < int(m[1]) <= len(docs) else None
        if d and d.get("url"):
            t["doc"] = {k: d.get(k) for k in ("titulo", "url", "tipo", "fecha")}
        t["fuente"] = "" if d else t["fuente"]
    return tarjetas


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
    docs = [{"tipo": "sesion", "titulo": "Comisión de Inclusión", "url": "https://x", "fecha": "2026-12-01"}]
    ts = citar([{"titulo": "a", "fuente": "[1]", "puntos": []}, {"titulo": "b", "fuente": "[7]", "puntos": []}], docs)
    assert ts[0]["doc"]["url"] == "https://x" and "doc" not in ts[1], ts
    assert "[1] Sesión" in prompt("¿qué pasó?", docs, "2026-12-02")
    assert consulta("¿Qué proyectos sobre agroquímicos avanzaron en Perú y Ecuador?") == ("agroquímicos", None)
    assert consulta("¿Qué pasó esta semana en Ecuador con biometría?") == ("biometría", "EC")
    print("ok")
