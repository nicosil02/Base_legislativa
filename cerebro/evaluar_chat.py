"""Evalua el chat del cerebro (Buscar en todo) con preguntas cuya respuesta ya
verificamos: alertas enviadas a clientes. Cada pregunta esta escrita con otras
palabras que la alerta, como la haria el analista. Pasa si el dato verificado
(una palabra) sale en la respuesta y toda tarjeta cita un documento real. Las
preguntas sin respuesta en el cerebro pasan si no inventa (sin tarjetas o lo dice).

    python -X utf8 -m cerebro.evaluar_chat                 # modelos de produccion
    python -X utf8 -m cerebro.evaluar_chat gemma-4-26b-a4b-it gemini-3.5-flash-lite   # expandir, responder

Necesita GEMINI_API_KEY y data/cerebro.db al dia. Espera entre preguntas para no
agotar el cupo por minuto. Al agregar casos, usar alertas recientes."""
from __future__ import annotations

import re
import sys
import time

# (pregunta, dato que debe aparecer; None = la respuesta NO esta en el cerebro)
CASOS = [
    ("¿Qué se aprobó sobre biometría en las compras del Estado?", "biométrica"),
    ("¿Qué pasó con la regulación de la inteligencia artificial en el Congreso esta semana?", "pendiente|no se incluy|exclu|dej"),
    ("¿Hay novedades sobre verificar la edad de los menores en internet?", "menores"),
    ("¿Qué medidas se tomaron contra el Fusarium en el banano?", "Piura"),
    ("¿Cómo le fue a ADN en las elecciones seccionales de Ecuador?", "siete|7 prefecturas"),
    ("¿Qué aprobó la autoridad de datos personales de Ecuador?", "2027"),
    ("¿Qué cambió la SBS sobre la validación de identidad en los pagos?", "BCRP"),
    ("¿Hay un proyecto sobre excluir proveedores de tecnología extranjeros?", "nacionalidad"),
    ("¿Qué pasó con el proyecto de inocuidad alimentaria en Diputados?", "aplaz"),
    ("¿Cuánto invertirán el BID y RENIEC en identidad digital?", "100 millones"),
    ("¿Qué dijo el canciller sobre el Escudo de las Américas?", "Escudo"),
    ("¿Quién es el nuevo director ejecutivo de Agrocalidad?", "Agrocalidad"),
    ("¿Cuándo entran en vigor los nuevos requisitos de SENASA para importar semillas?", "marzo"),
    ("¿Quién preside ahora el Comité Técnico Nacional de Plaguicidas en Ecuador?", "Rosero"),
    ("¿Qué acordaron Perú y Alemania en cooperación agraria?", "26 millones"),
    ("¿Qué prepublicó el MIDAGRI sobre suelos?", "suelos contaminados"),
    ("¿Qué pidieron la SPDP y la Defensoría sobre biometría en la ley de IA?", "Norma General|evaluaci[oó]n de impacto|alternativa sin biometr|consentimiento"),
    ("¿Qué sanciona el Decreto Legislativo 1744?", "1744"),
    ("¿Qué exige la nueva norma sobre pagos con tarjeta?", "multifactor"),
    ("¿Qué propone la SBS en materia antilavado?", "KYC"),
    ("¿Qué respondió el MIDAGRI en el Senado sobre los plaguicidas suspendidos?", "plaguicidas"),
    ("¿Hay un proyecto para crear farmacias públicas?", "FarmaPerú"),
    ("¿Hay iniciativas sobre precios máximos de medicamentos?", "precio"),
    ("¿Qué propone el proyecto sobre semillas nativas?", "semillas nativas"),
    ("¿Cuándo llegan los medicamentos que Ecuador compró a la India?", "Guayaquil"),
    ("¿Qué estrategia de ciberseguridad aprobó el Perú?", "2030"),
    ("¿Qué decidió la Asamblea de Ecuador sobre el cannabis recreativo esta semana?", None),
    ("¿Qué norma aprobó el Perú sobre vehículos autónomos este mes?", None),
    ("¿Qué dijo el ministro de Energía de Ecuador sobre centrales nucleares esta semana?", None),
    ("¿Cuántos votos tuvo en el Pleno de Perú la ley de teletrabajo para extranjeros?", None),
]

NIEGA = re.compile(r"(?i)\bno (hay|se (encontr|registr|menciona|detalla)|contienen|registran|incluyen|mencionan|tengo|existe)")


def main(expandir: str | None = None, responder: str | None = None, pausa: float = 8) -> int:
    from datetime import date

    from cerebro import tarjetas
    from cerebro.ui import conexion
    from core import llm
    from front.vistas import _docs_cerebro
    expandir, responder = expandir or tarjetas.MODELO_EXPANDIR, responder or tarjetas.MODELO_RESPUESTA
    tarjetas.MODELO_EXPANDIR = expandir
    conn = conexion()
    bien = 0
    fallos = []
    for pregunta, dato in CASOS:
        t = time.time()
        docs = _docs_cerebro(pregunta, conn)
        intro, ts = tarjetas.leer(llm.generar(tarjetas.prompt(pregunta, docs, date.today().isoformat()), modelo=responder))
        ts = tarjetas.citar(ts, docs)
        texto = intro + " " + " ".join(p["texto"] for x in ts for p in x["puntos"]) + " " + " ".join(x["titulo"] for x in ts)
        ok = bool(re.search(dato, texto, re.I)) if dato else (not ts or bool(NIEGA.search(intro)))  # dato: "a|b" acepta formas equivalentes
        bien += ok
        if not ok:
            fallos.append(pregunta)
        print(f"{'OK ' if ok else 'MAL'} {round(time.time() - t):>3}s {pregunta}\n      {intro[:220]}", flush=True)
        time.sleep(pausa)
    print(f"\n{expandir} + {responder}: {bien}/{len(CASOS)} correctas")
    for f in fallos:
        print("  falla:", f)
    return bien


if __name__ == "__main__":
    main(*sys.argv[1:3])
