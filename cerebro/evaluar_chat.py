"""Evalua el chat del cerebro (Buscar en todo) con preguntas cuya respuesta ya
verificamos: alertas enviadas a clientes. Cada pregunta esta escrita con otras
palabras que la alerta. Mide si el documento correcto llega al modelo (busqueda)
y si alguna tarjeta lo cita (respuesta).

    python -X utf8 -m cerebro.evaluar_chat

Necesita GEMINI_API_KEY y data/cerebro.db al dia. Al agregar casos, usar alertas
recientes y escribir la pregunta como la haria el analista, no copiando el titulo."""
from __future__ import annotations

import time

# (pregunta, claves aceptadas: cualquiera de las alertas/sesiones del mismo hecho)
CASOS = [
    ("¿Qué se aprobó sobre biometría en las compras del Estado?",
     {"alerta_incode_50"}, "validación biométrica"),
    ("¿Qué pasó con la regulación de la inteligencia artificial en el Congreso esta semana?",
     {"alerta_google_39", "alerta_incode_61"}, "pendiente"),
    ("¿Hay novedades sobre verificar la edad de los menores en internet?",
     {"alerta_incode_62", "alerta_google_42", "alerta_incode_49", "alerta_incode_60", "alerta_google_37"}, "menores"),
    ("¿Qué medidas se tomaron contra el Fusarium en el banano?",
     {"alerta_bayer_113", "alerta_syngenta_87"}, "Fusarium"),
    ("¿Cómo le fue a ADN en las elecciones seccionales de Ecuador?",
     {"alerta_bayer_115", "alerta_google_36", "alerta_syngenta_89", "alerta_incode_48"}, "siete"),
    ("¿Qué aprobó la autoridad de datos personales de Ecuador?",
     {"alerta_incode_43", "alerta_incode_44", "alerta_incode_45"}, "2027"),
    ("¿Qué cambió la SBS sobre la validación de identidad en los pagos?",
     {"alerta_incode_41"}, "BCRP"),
    ("¿Hay un proyecto sobre excluir proveedores de tecnología extranjeros?",
     {"alerta_google_41", "alerta_incode_54", "alerta_google_34"}, "nacionalidad"),
    ("¿Qué pasó con el proyecto de inocuidad alimentaria en Diputados?",
     None, "aplaz"),  # None: se busca la alerta por texto del titulo (clave cambia por cliente)
]


def main() -> None:
    from cerebro import tarjetas
    from cerebro.ui import conexion
    from core import llm
    from front.vistas import _docs_cerebro
    from datetime import date
    conn = conexion()
    hit_b = hit_r = 0
    for pregunta, claves, palabra in CASOS:
        t = time.time()
        docs = _docs_cerebro(pregunta, conn)
        if claves is None:
            claves = {d["clave"] for d in docs if d["tipo"] == "alerta" and palabra.lower() in (d["titulo"] or "").lower()} or {"?"}
        en_docs = bool(claves & {d["clave"] for d in docs})
        intro, ts = tarjetas.leer(llm.generar(tarjetas.prompt(pregunta, docs, date.today().isoformat()), modelo=llm.LITE))
        ts = tarjetas.citar(ts, docs)
        citada = bool(claves & {x["clave"] for x in ts})
        texto = (intro + " " + " ".join(p["texto"] for x in ts for p in x["puntos"])).lower()
        dato = palabra.lower() in texto  # el dato verificado sale en lo que se muestra
        hit_b += citada
        hit_r += dato
        print(f"{'OK ' if dato else 'MAL'} {'cita alerta' if citada else 'otra fuente'} {round(time.time() - t):>3}s {pregunta}\n      {intro[:200]}")
    print(f"\ndato correcto en la respuesta {hit_r}/{len(CASOS)} · cita la alerta verificada {hit_b}/{len(CASOS)}")


if __name__ == "__main__":
    main()
