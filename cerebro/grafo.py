"""Grafo de conocimiento del negocio con LightRAG (HKUDS/LightRAG): extrae
entidades (PLs, legisladores, ministros, comisiones, entidades, empresas,
clientes, temas) y sus relaciones de lo que ya junta la plataforma, para
responder preguntas que cruzan fuentes ("que paso esta semana con lo que le
importa a Bayer en Ecuador?", "quien empuja la ley X y en que comision
esta?"). cerebro/embeddings.py busca documentos parecidos; esto conecta los
hechos entre documentos.

Corpus acotado a proposito (el tier gratuito de Gemini limita llamadas):
perfil de cada cliente (notas.md), resumenes de sesiones del Congreso y la
Asamblea, PLs de los ultimos DIAS_PL dias (PE y EC) agrupados por dia, y
solo las noticias con alta afinidad con algun cliente (cerebro.embeddings).
Cada documento tiene un id estable: LightRAG no re-procesa lo ya hecho, asi
que cada corrida solo agrega lo nuevo (y reintenta lo que fallo).

Donde vive: data/grafo/ (archivos JSON/GraphML de LightRAG, sin servidor),
publicado como grafo.tar.gz.cifrado en el release "cerebro" - igual que cerebro.db.

Uso:
    python -m cerebro.grafo construir [max_docs]
    python -m cerebro.grafo preguntar "que le preocupa hoy a Bayer en Peru?"
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sqlite3
import sys
import tarfile
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GRAFO_DIR = REPO_ROOT / "data" / "grafo"
RELEASE_URL = "https://github.com/nicosil02/Base_legislativa/releases/download/cerebro/grafo.tar.gz.cifrado"

# No gemini-3.6-flash: su cupo gratuito (20/día) es el de los chats y una
# corrida del grafo lo agotó. Gemma solo si flash-lite se queda sin cupo.
LLM = "gemini-3.5-flash-lite"
LLM_RESPALDO = "gemma-4-26b-a4b-it"  # = core.llm.GEMMA
DIAS_PL = 60
DIAS_NOTICIAS = 30
# Noticias del filtro de clientes (alerts/filtro.py). Los "noticias_*" viejos
# entraron por afinidad con ruido: _construir los borra de a poco.
PREFIJO_NOTICIAS = "noticiasf_"
BORRAR_POR_CORRIDA = 10  # borrar re-arma entidades con el LLM: cupo gratuito
MAX_DOCS_POR_CORRIDA = 40  # techo de llamadas al LLM por corrida (tier gratuito)

# LightRAG 1.5 lee addon_params["entity_types_guidance"]; la lista vieja
# "entity_types" la ignora en silencio.
TIPOS_ENTIDAD = """Clasifica cada entidad con uno de estos tipos. Si ninguno aplica, usa `Otro`.

- ProyectoDeLey: proyectos de ley con su numero (ej. PL 00438-2026-2031-CD)
- Norma: leyes, decretos, resoluciones, reglamentos, sentencias
- Legislador: congresistas, senadores, diputados, asambleistas
- Funcionario: ministros, viceministros, jefes de entidades, presidentes de la Republica
- Comision: comisiones del Congreso o de la Asamblea, y el Pleno
- EntidadPublica: ministerios, organismos reguladores, tribunales, gobiernos regionales
- Empresa: empresas privadas, incluidos los clientes de Vali (Bayer, Syngenta, Google, Incode)
- Gremio: gremios, asociaciones, colegios profesionales, ONG
- Partido: partidos y bancadas politicas
- TemaRegulatorio: temas de politica publica (ej. desabastecimiento de medicamentos, datos personales)
- Producto: productos, medicamentos, ingredientes activos, cultivos, tecnologias
- Lugar: paises, regiones, ciudades"""


def _clave_gemini() -> str:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        try:
            import streamlit as st
            key = st.secrets.get("GEMINI_API_KEY")
        except Exception:
            key = None
    if not key:
        raise RuntimeError("Falta GEMINI_API_KEY")
    return key


async def _rag():
    import numpy as np
    from lightrag import LightRAG
    from lightrag.llm.gemini import gemini_complete_if_cache
    from lightrag.utils import wrap_embedding_func_with_attrs

    key = _clave_gemini()

    async def llm(prompt, system_prompt=None, history_messages=[], **kwargs):
        # gemini_model_complete ignora model_name y el respaldo a Gemma no
        # cambiaba de modelo: por eso gemini_complete_if_cache directo.
        #   - 429 por MINUTO (flash-lite gratis = 15/min): esperar y reintentar.
        #   - 429 por DIA: pasar a Gemma (cupo propio).
        #   - 503 (saturacion de Google): esperar y reintentar.
        modelo = LLM
        for intento in range(8):
            try:
                return await gemini_complete_if_cache(
                    modelo, prompt, system_prompt=system_prompt,
                    history_messages=history_messages, api_key=key, **kwargs)
            except Exception as e:
                txt = str(e)
                if "PerDay" in txt and modelo != LLM_RESPALDO:
                    modelo = LLM_RESPALDO
                    continue
                if intento < 7 and ("PerMinute" in txt or "503" in txt or "UNAVAILABLE" in txt):
                    await asyncio.sleep(65)
                    continue
                raise

    # Embeddings LOCALES (mismo modelo que cerebro/embeddings.py): el grafo
    # embebe miles de entidades y relaciones, y el tier gratuito de Gemini
    # corta en 1000 textos/dia. Gemini queda solo para extraer entidades y
    # redactar respuestas.
    # En la app web el modelo no se carga (tumbaba Streamlit): proceso aparte.
    from cerebro.embeddings import DIM, MODELO, _en_app_web, embeber, embeber_aparte
    embeber = embeber_aparte if _en_app_web() else embeber

    # max_token_size alto a propósito: con 128 LightRAG parte cada documento
    # antes de extraer entidades (~20x más llamadas a Gemini).
    @wrap_embedding_func_with_attrs(embedding_dim=DIM, max_token_size=8192, model_name=MODELO)
    async def emb(texts: list[str]) -> np.ndarray:
        return np.array(await asyncio.to_thread(embeber, texts), dtype=np.float32)

    GRAFO_DIR.mkdir(parents=True, exist_ok=True)
    rag = LightRAG(
        working_dir=str(GRAFO_DIR), llm_model_func=llm, llm_model_name=LLM, embedding_func=emb,
        llm_model_max_async=1,  # de a uno: el gratuito de flash-lite es 15 pedidos/minuto
        default_llm_timeout=900,  # las esperas por cupo (65 s x hasta 7) no deben contar como cuelgue
        addon_params={"language": "Spanish", "entity_types_guidance": TIPOS_ENTIDAD},
    )
    await rag.initialize_storages()
    return rag


# ------------------------------------------------------------------ documentos

def _db(nombre: str) -> Path | None:
    for p in (REPO_ROOT / nombre, Path.cwd() / nombre):
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


def documentos() -> list[tuple[str, str]]:
    """[(doc_id, texto)] con ids estables. Solo dias YA cerrados para PLs y
    noticias (un dia en curso cambiaria de contenido con el mismo id)."""
    hoy = date.today().isoformat()
    docs: list[tuple[str, str]] = []

    from cerebro.embeddings import CLIENTES, perfil_texto
    for c in CLIENTES:
        t = perfil_texto(c)
        if t:
            # el hash en el id: si Nicolas cambia el notas.md, entra como doc nuevo
            h = hashlib.sha1(t.encode("utf-8")).hexdigest()[:8]
            docs.append((f"cliente_{c}_{h}", f"Cliente de Vali Consultores: {c.upper()}.\n"
                                              f"Lo que le importa y le preocupa:\n{t}"))

    from congreso_live.resumenes_store import list_resumenes
    resumenes = list_resumenes(REPO_ROOT / 'data' / 'transcripciones_resumenes.json')
    pe = _db("proyectos.db")
    if pe:
        c = sqlite3.connect(f"file:{pe}?mode=ro", uri=True)
        for vid, tipo, titulo, fecha in c.execute(
                "SELECT video_id, tipo, titulo, fecha FROM sesiones_transcripciones"):
            r = resumenes.get(vid)
            if not r or "en curso" in r["resumen"]:
                continue  # sin resumen todavia, o sesion que sigue creciendo
            pais = "Ecuador (Asamblea Nacional)" if tipo.endswith("(EC)") else "Perú (Congreso)"
            ideas = "\n".join(f"- {i}" for i in r.get("ideas_clave", []))
            docs.append((f"sesion_{vid}", f"Sesión legislativa, {pais}. {tipo}. {titulo}. Fecha: {fecha}.\n"
                                          f"Resumen: {r['resumen']}\nIdeas clave:\n{ideas}"))

        desde = (date.today() - timedelta(days=DIAS_PL)).isoformat()
        por_dia: dict[str, list[str]] = {}
        for num, titulo, sumilla, fec, tema, estado, grupo in c.execute(
                """SELECT proyecto_ley, titulo, sumilla, substr(fec_presentacion,1,10), tema, estado,
                          grupo_parlamentario FROM proyectos WHERE substr(fec_presentacion,1,10) >= ?""",
                (desde,)):
            if fec and fec < hoy:
                por_dia.setdefault(fec, []).append(
                    f"- PL {num} ({tema or 's/tema'}, {estado or 's/estado'}, {grupo or 's/bancada'}): "
                    f"{titulo}. {sumilla or ''}")
        for fec, pls in por_dia.items():
            docs.append((f"pls_PE_{fec}", f"Proyectos de ley presentados en el Congreso del Perú el {fec}:\n"
                                         + "\n".join(pls)))

        noticias = _noticias_filtradas(c, hoy)
        c.close()
        for (pais, fec), items in noticias.items():
            docs.append((f"{PREFIJO_NOTICIAS}{pais}_{fec}", f"Noticias relevantes para clientes, {pais}, {fec}:\n"
                                                           + "\n".join(items)))

    ec = _db("proyectos_ec.db")
    if ec:
        c = sqlite3.connect(f"file:{ec}?mode=ro", uri=True)
        desde = (date.today() - timedelta(days=DIAS_PL)).isoformat()
        por_dia = {}
        for num, titulo, estado, comision, fec, tema in c.execute(
                """SELECT n_tramite, titulo, estado, comision_asignada,
                          substr(COALESCE(fec_presentacion, fec_documento),1,10), tema
                   FROM proyectos WHERE substr(COALESCE(fec_presentacion, fec_documento),1,10) >= ?""",
                (desde,)):
            if fec and fec < hoy:
                por_dia.setdefault(fec, []).append(
                    f"- PL {num} ({tema or 's/tema'}, {estado or 's/estado'}, comisión: {comision or '-'}): {titulo}")
        c.close()
        for fec, pls in por_dia.items():
            docs.append((f"pls_EC_{fec}", f"Proyectos de ley en la Asamblea Nacional del Ecuador, {fec}:\n"
                                         + "\n".join(pls)))
    return docs


def _noticias_filtradas(conn: sqlite3.Connection, hoy: str) -> dict[tuple[str, str], list[str]]:
    """Noticias de dias cerrados que alerts/filtro.py marco "le interesa" a un
    cliente, con el por que, agrupadas por (pais, dia). {} si no hay cerebro.
    Antes era afinidad >= 0.62 y entraba ruido como "relevante" (viajes de la
    Marina, ordenanzas regionales, columnas de opinion)."""
    try:
        from cerebro.embeddings import conectar
        cer = conectar()
        veredictos: dict[int, list[str]] = {}
        for clave, cliente, por_que in cer.execute(
                "SELECT clave, cliente, por_que FROM relevancia WHERE interesa = 1 AND clave LIKE 'noticia_%'"):
            veredictos.setdefault(int(clave.split("_", 1)[1]), []).append(f"{cliente}: {por_que}")
    except Exception:
        return {}
    if not veredictos:
        return {}
    desde = (date.today() - timedelta(days=DIAS_NOTICIAS)).isoformat()
    lista = ",".join(map(str, veredictos))
    out: dict[tuple[str, str], list[str]] = {}
    # ponytail: un dia ya cerrado que recibe veredictos tarde (el filtro mira 48 h)
    # no se actualiza en el grafo; si pasa seguido, esperar 2 dias para insertarlo.
    for nid, titulo, resumen, pais, fuente, dia in conn.execute(
            f"""SELECT n.id, n.titulo, n.resumen, f.pais, f.nombre,
                       substr(COALESCE(n.fecha_pub, n.first_seen_at),1,10) AS dia
                FROM noticias n JOIN noticias_fuentes f ON f.id = n.fuente_id
                WHERE n.id IN ({lista}) AND dia >= ? AND dia < ?""", (desde, hoy)):
        out.setdefault((pais or "PE", dia), []).append(
            f"- [{fuente}] {titulo}. {re.sub(r'<[^>]+>', '', resumen or '')[:400]} (le interesa a {'; '.join(veredictos[nid])})")
    return out


# ------------------------------------------------------------------ construir / preguntar

async def _construir(max_docs: int) -> dict:
    rag = await _rag()
    try:
        from lightrag.base import DocStatus

        docs = documentos()
        # Solo los PROCESSED cuentan como hechos: los FAILED (ej. corte por el
        # limite diario de Gemini) se vuelven a mandar en la proxima corrida.
        ya = set((await rag.doc_status.get_docs_by_statuses([DocStatus.PROCESSED])).keys())
        fallidos = set((await rag.doc_status.get_docs_by_statuses([DocStatus.FAILED])).keys())
        # Lo mas nuevo primero, igual que cerebro/embeddings.py.
        nuevos = sorted([d for d in docs if d[0] not in ya], key=lambda d: d[0].split("_")[-1], reverse=True)
        nuevos = [d for d in nuevos if d[0].startswith("cliente_")] + \
                 [d for d in nuevos if not d[0].startswith("cliente_")]
        lote = nuevos[:max_docs]
        # LightRAG no reinserta un id FAILED: se borra primero.
        for doc_id, _ in lote:
            if doc_id in fallidos:
                await rag.adelete_by_doc_id(doc_id)
        if lote:
            await rag.ainsert([t for _, t in lote], ids=[i for i, _ in lote])
        # Noticias viejas por afinidad: las FAILED no tienen entidades (borrado
        # gratis); las PROCESSED de a pocas por el cupo.
        viejos = sorted(k for k in fallidos if k.startswith("noticias_")) + \
            sorted(k for k in ya if k.startswith("noticias_"))[:BORRAR_POR_CORRIDA]
        for doc_id in viejos:
            await rag.adelete_by_doc_id(doc_id)
        return {"documentos": len(docs), "ya_en_grafo": len(ya), "insertados": len(lote),
                "pendientes": len(nuevos) - len(lote), "borrados_viejos": len(viejos)}
    finally:
        await rag.finalize_storages()


def construir(max_docs: int = MAX_DOCS_POR_CORRIDA) -> dict:
    return asyncio.run(_construir(max_docs))


DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
# ponytail: lista a mano; si una pregunta con tiempo no encuentra nada, sumar la palabra.
PALABRAS_TIEMPO = ("hoy", "ayer", "semana", "recient", "últim", "ultim", "pasado", "pasó", "paso",
                   "lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _con_fechas(pregunta: str) -> str:
    """El grafo no sabe que dia es: "hoy" o "el fin de semana" no encontraban
    nada aunque los documentos (noticias_PE_2026-10-18...) estaban. Las
    fechas en ISO, igual que en los documentos, para que la busqueda las use."""
    if not any(p in pregunta.lower() for p in PALABRAS_TIEMPO):
        return pregunta
    hoy = date.today()
    dias = ", ".join(f"{DIAS_SEMANA[d.weekday()]} {d.isoformat()}"
                     for d in (hoy - timedelta(days=i) for i in range(1, 8)))
    return (f"{pregunta}\n\n(Hoy es {DIAS_SEMANA[hoy.weekday()]} {hoy.isoformat()}. Días anteriores: {dias}. "
            f"El grafo solo tiene días ya cerrados, no el de hoy.)")


def _sin_plantilla(texto: str) -> str:
    """LightRAG pide una seccion References; sin fuentes el modelo copiaba el
    ejemplo de su plantilla ("[] Document Title One")."""
    if "Document Title" in texto:
        i = texto.rfind("References")
        if i != -1:
            texto = texto[:i].rstrip(" #\n")
    return texto


async def _preguntar(pregunta: str, modo: str, instrucciones: str | None = None) -> str:
    from lightrag import QueryParam
    rag = await _rag()
    try:
        r = await rag.aquery_llm(_con_fechas(pregunta), param=QueryParam(
            mode=modo,
            enable_rerank=False,  # no hay modelo de rerank configurado (evita el aviso)
            # Mismas reglas de escritura que las alertas; sin esto abría con un saludo.
            user_prompt=instrucciones or ("Responde en español simple y directo, sin saludo ni introducción. "
                         "Empieza por la respuesta. No uses los dos puntos como conector ni "
                         "frases de relleno. Cita los PL, sesiones y noticias concretos en que "
                         "te basas. Si la información no está, dilo en vez de suponer."),
        ))
        # aquery() se traga los errores y devuelve None (la web mostraba "None").
        texto = (r.get("llm_response") or {}).get("content")
        if not texto:
            raise RuntimeError(r.get("message") or "el grafo no devolvio respuesta")
        return _sin_plantilla(texto)
    finally:
        await rag.finalize_storages()


def preguntar(pregunta: str, modo: str = "mix", instrucciones: str | None = None) -> str:
    """instrucciones: reemplaza las reglas de escritura (cerebro/tarjetas.py pide un formato fijo)."""
    return asyncio.run(_preguntar(pregunta, modo, instrucciones))


def empaquetar(destino: Path | None = None) -> Path:
    destino = destino or REPO_ROOT / "data" / "grafo.tar.gz"
    with tarfile.open(destino, "w:gz") as tar:
        tar.add(GRAFO_DIR, arcname="grafo")
    return destino


def descargar_si_falta(max_edad_seg: int = 3 * 3600) -> bool:
    """Para la app: baja y descomprime grafo.tar.gz del release si no hay
    copia local reciente. False si no se pudo."""
    marca = GRAFO_DIR / ".descargado"
    if marca.exists() and time.time() - marca.stat().st_mtime < max_edad_seg:
        return True
    try:
        tmp = REPO_ROOT / "data" / "grafo.tar.gz"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        from clientes import privado
        with urllib.request.urlopen(RELEASE_URL, timeout=120) as r:
            privado.abrir_archivo(r, tmp)
        with tarfile.open(tmp) as tar:
            tar.extractall(REPO_ROOT / "data", filter="data")
        marca.touch()
        return True
    except Exception as e:
        print(f"[grafo] no pude bajar {RELEASE_URL}: {e}")
        return (GRAFO_DIR / "graph_chunk_entity_relation.graphml").exists()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "construir":
        print(construir(int(sys.argv[2]) if len(sys.argv) > 2 else MAX_DOCS_POR_CORRIDA))
    elif cmd == "preguntar":
        print(preguntar(" ".join(sys.argv[2:])))
    elif cmd == "empaquetar":
        print(empaquetar())
    else:
        sys.exit("Uso: python -m cerebro.grafo construir [max] | preguntar TEXTO | empaquetar")
