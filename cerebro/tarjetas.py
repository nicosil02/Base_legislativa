"""La respuesta del cerebro en tarjetas (como Dapper Chat): una frase arriba y
una tarjeta por proyecto, sesion o norma, cada una con su enlace.

Se buscan los documentos mas cercanos en todo el cerebro (busqueda hibrida,
al dia), van numerados al modelo y cada tarjeta cita su numero: el enlace
sale de ese documento, nunca lo escribe el modelo. El grafo (LightRAG) no
sirve aqui: el 2/12 tenia 1.336 de 43.964 documentos y no veia la semana."""
from __future__ import annotations

import re
from itertools import zip_longest

FORMATO = """Responde en español simple y directo, sin saludo. No uses los dos puntos como conector salvo en las
viñetas. Usa solo los DOCUMENTOS de abajo, sin inventar. Si no responden exactamente la pregunta, igual cuenta
lo más relacionado que sí encontraste (lo más reciente primero) y di en el resumen qué parte no está. Nunca
hagas una tarjeta para decir que falta información. Prefiere hechos con fecha, etapa, votación o plazo.
No digas que algo avanzó, se aprobó o pasó hace poco si su fecha o su último cambio tiene más de 3 meses: eso es
antecedente y se dice así ("sigue en comisión desde 2023"). Cada viñeta debe estar escrita en el documento citado.
Usa EXACTAMENTE este formato:

RESUMEN: una o dos frases con la respuesta.

### Título corto del proyecto, sesión, norma o hecho | Etiqueta de 1 a 3 palabras (ej. Comisión de Salud, Pleno, SBS)
- Palabra clave: una frase con el dato (ej. Estado, Votación, Plazo, Quién, Riesgo)
- Palabra clave: otra frase
Fuente: [número del documento en que te basas]

Entre 1 y 4 bloques ###, solo con hechos que estén en los documentos."""

# Modelos de cada paso (core/llm.py). Comparados con cerebro/evaluar_chat.py.
# MODELO_EXPANDIR = None: las busquedas salen de SINONIMOS sin llamar al modelo (una
# llamada por pregunta en vez de dos: la mitad del cupo y mas rapido).
MODELO_EXPANDIR = None
MODELO_RESPUESTA = "gemini-3.5-flash-lite"

ETIQUETA = {"pl": "Proyecto de ley", "noticia": "Noticia", "sesion": "Sesión", "alerta": "Alerta enviada"}

# La pregunta entera diluye la busqueda ("¿Qué proyectos sobre agroquímicos avanzaron...?" traia
# noticias de agro en general); con estas palabras fuera queda el tema.
VACIAS = set("""qué que cual cuál cuales cuáles como cómo quien quién quienes quiénes cuando cuándo donde dónde hay hubo
se sobre en y o de del la las los el lo un una unos unas al a con por para su sus esta este estos estas esa ese
semana hoy ayer mes dia día dias días ultimo último ultima última ultimos últimos ultimas últimas reciente recientes
paso pasó pasaron dijo dijeron avanzo avanzó avanzaron dicen dice hizo hicieron han ha fue fueron tema temas
proyecto proyectos ley leyes novedades novedad algo nuevo nueva me nos le les mi""".split())
PAISES = {"peru": "PE", "perú": "PE", "ecuador": "EC"}


EXPANDIR = """Vas a buscar en una base de proyectos de ley, sesiones del Congreso, noticias, normas y alertas de
Perú y Ecuador. Convierte la pregunta en búsquedas cortas. Responde solo JSON:
{"busquedas": [5 frases de 1 a 3 palabras, como titularía una noticia o un proyecto de ley sobre el tema: el tema,
sus sinónimos, las tecnologías o figuras legales concretas que abarca y las instituciones que lo regulan.
Ej. "agroquímicos" -> "plaguicidas", "inocuidad alimentaria", "registro de plaguicidas", "SENASA", "Agrocalidad".
Ej. "identidad digital" -> "biometría", "validación biométrica", "DNI electrónico", "RENIEC", "suplantación de identidad".
Nunca palabras genéricas como Congreso, comisiones, ministros, proyectos o noticias: eso va en "tipo"],
"tipo": "sesion" si pregunta por comisiones, plenos o lo que dijeron autoridades en sesión, "pl" si por proyectos de ley,
"noticia" si por noticias o normas, si no null,
"pais": "PE" o "EC" si la pregunta nombra solo uno, si no null,
"dias": cuántos días hacia atrás mira la pregunta (hoy 1, esta semana 8, este mes 31, recientes 60) o null si no dice}

PREGUNTA: """


def plan(respuesta_json: str, pregunta: str) -> dict:
    """{busquedas, pais, dias} del modelo; si no entrega JSON util, las palabras de la pregunta."""
    import json
    try:
        p = json.loads(respuesta_json)
        bs = [b for b in p.get("busquedas", []) if isinstance(b, str) and b.strip()][:5]
        if bs:
            dias = p.get("dias")
            return {"busquedas": bs, "pais": p.get("pais") if p.get("pais") in ("PE", "EC") else None,
                    "tipo": p.get("tipo") if p.get("tipo") in ETIQUETA else None,
                    "dias": int(dias) if isinstance(dias, (int, float)) and dias > 0 else None}
    except (ValueError, TypeError, AttributeError):
        pass
    tema, pais = consulta(pregunta)
    return {"busquedas": [tema], "pais": pais, "tipo": None, "dias": None}


# Sinonimos de los temas de los clientes (Google, Incode, Bayer Farma/Crop, Syngenta) para
# buscar sin gastar una llamada al modelo. Un grupo se activa si la pregunta nombra
# cualquiera de sus terminos y suma los otros como busquedas. Agregar grupos cuando
# cerebro/evaluar_chat.py muestre una pregunta que no encuentra.
SINONIMOS = [
    # Incode: identidad
    ["identidad digital", "biometría", "biométrica", "validación biométrica", "verificación de identidad", "RENIEC", "DNI electrónico", "DNI digital", "Registro Civil", "suplantación de identidad"],
    ["verificación de edad", "menores de edad", "niñas, niños y adolescentes", "redes sociales", "plataformas digitales", "entornos digitales"],
    ["datos personales", "protección de datos", "SPDP", "ANPD", "portabilidad de datos", "datos crediticios"],
    ["lavado de activos", "antilavado", "KYC", "debida diligencia", "UIF", "SBS", "Superintendencia de Bancos"],
    ["pagos", "pagos digitales", "transferencias", "BCRP", "tarjetas", "autenticación", "billeteras digitales"],
    ["ciberseguridad", "ciberdelitos", "delitos informáticos", "ciberataque", "fraude digital"],
    # Google
    ["inteligencia artificial", "IA", "algoritmos", "sistemas de inteligencia artificial", "deepfake"],
    ["plataformas digitales", "redes sociales", "servicios digitales", "OSIPTEL", "ARCOTEL", "telecomunicaciones", "conectividad", "internet"],
    ["transformación digital", "gobierno digital", "soberanía digital", "agenda digital", "neutralidad tecnológica", "proveedores tecnológicos"],
    ["OCDE", "adhesión a la OCDE", "evaluación ambiental"],
    # Bayer Crop / Syngenta
    ["agroquímicos", "plaguicidas", "pesticidas", "fitosanitarios", "insumos agrícolas", "glifosato", "registro de plaguicidas", "SENASA", "Agrocalidad"],
    ["inocuidad", "inocuidad alimentaria", "inocuidad de los alimentos", "residuos de plaguicidas", "sanidad agraria"],
    ["semillas", "semillas nativas", "Ley de Semillas", "obtentores", "transgénicos", "OGM", "biotecnología"],
    ["Fusarium", "Fusarium R4T", "banano", "plagas", "cuarentena", "medidas fitosanitarias"],
    ["El Niño", "fenómeno El Niño", "lluvias", "emergencia agraria", "pérdidas agrícolas", "seguro agrario"],
    ["agricultura", "agro", "MIDAGRI", "MAG", "agroexportación", "productores agrícolas", "cooperación agraria"],
    ["suelos", "suelos contaminados", "residuos agrarios", "envases fitosanitarios", "economía circular"],
    # Bayer Farma
    ["medicamentos", "fármacos", "genéricos", "patentes", "DIGEMID", "ARCSA", "precios de medicamentos", "farmacias"],
    ["salud", "MINSA", "MSP", "EsSalud", "IESS", "pacientes", "oncológicos", "enfermedades raras", "SUSALUD"],
    # Coyuntura
    ["elecciones", "elecciones seccionales", "CNE", "JNE", "prefecturas", "alcaldías", "votos", "candidatos"],
    ["presupuesto", "Presupuesto 2027", "proforma", "MEF", "Ministerio de Finanzas"],
    ["Escudo de las Américas", "canciller", "Cancillería", "relaciones exteriores", "APEC", "Estados Unidos", "China"],
]
_TIPO_REGLAS = [("sesion", r"comisi[oó]n|comisiones|sesi[oó]n|pleno|debat|dijo|dijeron|declar|respondi"),
                ("pl", r"\bproyectos?\b|\bpl\b|iniciativa|propone|propuesta de ley"),
                ("noticia", r"\bnorma|resoluci[oó]n|decreto|reglamento|publicó|prepublic")]
_DIAS_REGLAS = [(1, r"\bhoy\b"), (2, r"\bayer\b"), (8, r"\bsemana\b"), (31, r"\bmes\b"), (60, r"reciente|[uú]ltim")]


def _sin_tilde(t: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if not unicodedata.combining(c))


def plan_local(pregunta: str) -> dict:
    """Lo mismo que plan() del modelo pero sin llamarlo: las palabras de la pregunta,
    los sinonimos de los grupos que nombra, y tipo, pais y dias por reglas."""
    tema, pais = consulta(pregunta)
    p = _sin_tilde(pregunta)
    busquedas = [tema]
    grupos = [[t for t in g if not re.search(rf"\b{re.escape(_sin_tilde(t))}\b", p)][:5]
              for g in SINONIMOS if any(re.search(rf"\b{re.escape(_sin_tilde(t))}\b", p) for t in g)]
    # intercalados: con el tope de 8 cada tema nombrado aporta (antes biometria+datos llenaban
    # el cupo y "IA" no buscaba "inteligencia artificial", 3/12)
    busquedas += [t for fila in zip_longest(*grupos) for t in fila if t]
    vistos, unicas = set(), []
    for b in busquedas:
        if _sin_tilde(b) not in vistos:
            vistos.add(_sin_tilde(b))
            unicas.append(b)
    tipo = next((t for t, rx in _TIPO_REGLAS if re.search(rx, p)), None)
    dias = next((d for d, rx in _DIAS_REGLAS if re.search(rx, p)), None)
    return {"busquedas": unicas[:8], "pais": pais, "tipo": tipo, "dias": dias}


def juntar(listas: list[list[dict]], corte: str | None, reciente: str, n: int = 18, tipo: str | None = None) -> list[dict]:
    """Une los resultados de varias busquedas: suma 1/(5+puesto) por lista, x1.5 si es
    de los ultimos meses (`reciente`) x2 y x1.5 si es del `tipo` pedido. Con `corte` (ventana
    pedida) va primero lo de la ventana."""
    puntos: dict[str, float] = {}
    docs: dict[str, dict] = {}
    for lista in listas:
        for i, d in enumerate(lista):
            docs[d["clave"]] = d
            puntos[d["clave"]] = puntos.get(d["clave"], 0) + 1 / (5 + i)
    for c, d in docs.items():
        if (d.get("fecha") or "") >= reciente:  # "avanzaron", "qué pasó": lo vigente pesa mas que un PL de 2022
            puntos[c] *= 2
        if tipo and d.get("tipo") == tipo:
            puntos[c] *= 1.5
        if d.get("tipo") == "alerta":  # ya verificada frase por frase contra su fuente
            puntos[c] *= 1.5
    orden = sorted(docs, key=lambda c: -puntos[c])
    if corte:
        orden = [c for c in orden if (docs[c].get("fecha") or "") >= corte] + [c for c in orden if (docs[c].get("fecha") or "") < corte]
    return [docs[c] for c in orden[:n]]


def consulta(pregunta: str) -> tuple[str, str | None]:
    """(palabras del tema, pais si nombra uno solo). Sin nada util: la pregunta tal cual."""
    ws = re.findall(r"[\wáéíóúñü]+", pregunta.lower())
    paises = {PAISES[w] for w in ws if w in PAISES}
    tema = " ".join(w for w in ws if w not in VACIAS and w not in PAISES)
    return tema or pregunta, paises.pop() if len(paises) == 1 else None


# caracteres por documento: la alerta casi entera (verificada; a 900 se cortaba lo que pidio
# la SPDP y la respuesta solo repetia el titulo, 3/12), sesion 900, el resto 450
_LARGO = {"alerta": 2500, "sesion": 900}


def prompt(pregunta: str, docs: list[dict], hoy: str) -> str:
    """docs: [{tipo, pais, fecha, titulo, texto}] en el orden en que se citan ([1] es el primero)."""
    bloques = [f"[{i}] {ETIQUETA.get(d['tipo'], d['tipo'])} · {d.get('pais') or ''} · {d.get('fecha') or 's/f'} · {d.get('titulo') or ''}\n"
               f"{(d.get('texto') or '')[:d.get('largo') or _LARGO.get(d['tipo'], 450)]}" for i, d in enumerate(docs, 1)]
    return f"{FORMATO}\n\nHoy es {hoy}.\n\nPREGUNTA: {pregunta}\n\nDOCUMENTOS:\n\n" + "\n\n".join(bloques)


def citar(tarjetas: list[dict], docs: list[dict]) -> list[dict]:
    """Solo quedan las tarjetas que citan un documento [n] que existe: una tarjeta sin
    fuente verificable no se muestra. El enlace sale del documento citado."""
    out = []
    for t in tarjetas:
        m = re.search(r"\[(\d+)\]", t["fuente"])
        d = docs[int(m[1]) - 1] if m and 0 < int(m[1]) <= len(docs) else None
        if not d:
            continue
        # sin enlace: nunca el titulo interno de la alerta ("bayer: ..."), que el front mostraba como "Según bayer: ..."
        fecha = "/".join(reversed((d.get("fecha") or "")[:10].split("-")))
        t["fuente"] = "" if d.get("url") else (f"la alerta enviada el {fecha}" if d.get("tipo") == "alerta" else (d.get("titulo") or ""))
        t["doc"] = {k: d.get(k) for k in ("titulo", "url", "tipo", "fecha", "clave")} if d.get("url") else None
        t["clave"] = d.get("clave")
        out.append(t)
    return out


def prefijos(termino: str) -> str:
    """Consulta FTS5 por raiz: "inocuidad alimentaria" -> "inocui"* "alimen"*, que tambien
    encuentra "INOCUIDAD DE LOS ALIMENTOS" (la busqueda exacta no). "" si no queda nada."""
    ws = [w for w in re.findall(r"[\wáéíóúñü]+", termino.lower()) if len(w) >= 4 and w not in VACIAS and w not in PAISES]
    return " ".join(f'"{w[:6]}"*' for w in ws)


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
    assert len(ts) == 1 and ts[0]["doc"]["url"] == "https://x", ts  # [7] no existe: fuera
    assert prefijos("inocuidad alimentaria de Perú") == '"inocui"* "alimen"*', prefijos("inocuidad alimentaria de Perú")
    assert "[1] Sesión" in prompt("¿qué pasó?", docs, "2026-12-02")
    assert consulta("¿Qué proyectos sobre agroquímicos avanzaron en Perú y Ecuador?") == ("agroquímicos", None)
    assert consulta("¿Qué pasó esta semana en Ecuador con biometría?") == ("biometría", "EC")
    assert plan('{"busquedas": ["plaguicidas", "SENASA"], "pais": "XX", "dias": 8}', "x") == {"busquedas": ["plaguicidas", "SENASA"], "pais": None, "tipo": None, "dias": 8}
    assert plan("no es json", "¿Qué pasó en Perú con agroquímicos?") == {"busquedas": ["agroquímicos"], "pais": "PE", "tipo": None, "dias": None}
    a, b, v = ({"clave": k, "fecha": f} for k, f in (("a", "2020-01-01"), ("b", "2026-12-01"), ("v", "2019-01-01")))
    assert [d["clave"] for d in juntar([[a, b], [a]], None, "2026-09-01")] == ["a", "b"]  # en dos listas gana
    assert [d["clave"] for d in juntar([[a, v, b]], "2026-11-24", "2026-09-01")][0] == "b"  # ventana pedida primero
    pl = plan_local("¿Qué proyectos sobre agroquímicos avanzaron en Perú esta semana?")
    assert "plaguicidas" in pl["busquedas"] and pl["pais"] == "PE" and pl["tipo"] == "pl" and pl["dias"] == 8, pl
    assert plan_local("¿Qué dijo la comisión sobre biometría?")["tipo"] == "sesion"
    assert "IA" not in plan_local("¿Qué pasó el día de hoy con el presupuesto?")["busquedas"]
    print("ok")
