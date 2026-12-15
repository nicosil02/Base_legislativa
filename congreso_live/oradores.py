"""Transcripcion ordenada por turnos: quien habla y cuando.

1. Separa voces del audio (sherpa-onnx: pyannote + titanet, sin cuenta ni token).
2. Junta las frases de Whisper (con hora) en turnos por voz.
3. Gemma lee los turnos con la lista de legisladores y dice quien habla en cada uno.
   La etiqueta de voz falla (junta a dos personas o parte a una), por eso se nombra
   turno por turno y no voz por voz. Un legislador solo se nombra con pista fuerte
   (le dieron la palabra, se presenta o le agradecen por su nombre) y con el nombre
   exacto de la lista; los "a favor" sueltos de una votacion no se nombran (esos votos
   ya salen de las actas). Lo demas queda "Sin identificar".

Guarda en sesiones_turnos (parte "transcripciones" de proyectos.db, core/partes.py).

    python -m congreso_live.oradores pendientes [--max-min 150]   # sesiones recientes sin turnos
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.request
from pathlib import Path

CACHE = Path.home() / ".cache" / "vali_oradores"
_REL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
MODELOS = {
    "segmentacion.tar.bz2": _REL + "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "voz.onnx": _REL + "speaker-recongition-models/nemo_en_titanet_small.onnx",
}
UMBRAL = 0.85  # 28 voces en una comision de 68 min (0.6 con otro modelo daba 57)
POR_LLAMADA = 30  # turnos por lectura: con 60 (~12k tokens) dos lecturas seguidas pasaban el cupo de Gemma
# (16.000 tokens por minuto) y el 2/12 quedaba 6% de lo transcrito "pendiente"
PAUSA = 25  # segundos entre lecturas, por el mismo cupo
CARGOS = ("presiden", "secretari", "ministr", "viceministr", "director", "gerente", "jefe", "superintendent",
          "defensor", "fiscal", "alcalde", "gobernador", "invitad", "funcionari", "asesor", "representante")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS sesiones_turnos (
        video_id TEXT PRIMARY KEY, turnos TEXT NOT NULL, hecho_at TEXT NOT NULL)""")


def _modelos() -> tuple[Path, Path]:
    CACHE.mkdir(parents=True, exist_ok=True)
    seg = CACHE / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    if not seg.exists():
        import tarfile
        tar = CACHE / "segmentacion.tar.bz2"
        urllib.request.urlretrieve(MODELOS["segmentacion.tar.bz2"], tar)
        with tarfile.open(tar) as t:
            t.extractall(CACHE, filter="data")
        tar.unlink()
    voz = CACHE / "voz.onnx"
    if not voz.exists():
        urllib.request.urlretrieve(MODELOS["voz.onnx"], voz)
    return seg, voz


def voces(audio) -> list[tuple[float, float, int]]:
    """[(inicio, fin, voz)] de un arreglo float32 a 16 kHz."""
    import sherpa_onnx
    seg, voz = _modelos()
    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(seg)), num_threads=4),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(voz), num_threads=4),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=UMBRAL),
        min_duration_on=0.3, min_duration_off=0.5)
    r = sherpa_onnx.OfflineSpeakerDiarization(cfg).process(audio).sort_by_start_time()
    return [(s.start, s.end, s.speaker) for s in r]


def turnos(frases: list[dict], tramos: list[tuple[float, float, int]]) -> list[dict]:
    """Frases de Whisper [{start, end, text}] juntas por voz: [{voz, ini, texto}]."""
    out = []
    for f in frases:
        solape: dict[int, float] = {}
        for a, b, k in tramos:
            o = min(f["end"], b) - max(f["start"], a)
            if o > 0:
                solape[k] = solape.get(k, 0) + o
        k = max(solape, key=solape.get) if solape else -1
        if out and out[-1]["voz"] == k:
            out[-1]["texto"] += " " + f["text"]
        else:
            out.append({"voz": k, "ini": round(f["start"]), "texto": f["text"]})
    return out


def _gente(tipo: str, camara: str | None = None) -> list[str]:
    from consultas.integrantes import integrantes
    pais = "EC" if tipo.endswith("(EC)") else "PE"
    return sorted(p["nombre"] for p in integrantes() if p["pais"] == pais and (not camara or p["camara"] == camara))


_ASIST = ("https://wb2server.congreso.gob.pe/service-alfresco/alfresko/detalle/preview/file"
          "?idDocument={}&key=47j6sp1KH2elP2IphiOp78e")
_CARGO_COMISION = re.compile(r"\b(President[ea]|Vicepresident[ea]|Secretari[oa]|Titular|Accesitari[oa])\b")


def miembros(texto_asistencia: str, gente: list[dict]) -> list[tuple[str, str]]:
    """[(nombre oficial, cargo)] de la constancia de asistencia de una comision PE: cada fila
    trae "APELLIDOS, NOMBRES Cargo Bancada ...". El nombre se busca en la lista oficial
    (apellidos y primer nombre en la fila) porque el nombre de la comision se pega delante."""
    from core.text import norm
    out = []
    for fila in texto_asistencia.splitlines():
        m = _CARGO_COMISION.search(fila)
        if not m:
            continue
        f = norm(fila[:m.start()])
        for p in gente:
            ap, _, pila = norm(p["nombre"]).partition(",")
            if ap.strip() and ap.strip() in f and pila.split()[:1] and pila.split()[0] in f.split():
                out.append((p["nombre"], m[1].capitalize()))
                break
    return list(dict.fromkeys(out))


_PRESIDE = re.compile(r"bajo la presidencia de(?:l| la)? (?:senor(?:a|ita)? )?(?:diputad[oa]|senador[a]?|congresista)? ?((?:\S+ ){1,6})")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
          "octubre", "noviembre", "diciembre")


def _en_texto(t: str, p: dict) -> re.Match | None:
    """Donde sale p ("Apellidos, Nombres") escrito "Nombres Apellidos" en el texto normalizado."""
    from core.text import norm
    ap, _, pila = norm(p["nombre"]).partition(",")
    if not pila.split():
        return None
    return re.search(rf"\b{re.escape(pila.split()[0])}(?: \S+){{0,3}} {re.escape(' '.join(ap.split()))}\b", t)


def miembros_acta(texto: str, gente: list[dict]) -> list[tuple[str, str]]:
    """[(nombre oficial, cargo)] de un acta de comision PE, donde los nombres van como
    "Svieta Valia Fernández González": primer nombre y apellidos de la lista oficial. Quien
    figura "bajo la presidencia de la senorita diputada X" es el Presidente; "X (vicepresidenta)"
    o "X, secretario" toman ese cargo; el resto "Integrante"."""
    from core.text import norm
    t = " ".join(norm(texto).split())
    m = _PRESIDE.search(t)
    preside = (m[1] if m else "") + " "
    out = []
    for p in gente:
        if not (e := _en_texto(t, p)):
            continue
        junto = re.match(r"\W{0,3}(vicepresident|secretari)", t[e.end():e.end() + 20])
        cargo = ("Presidente" if _en_texto(preside, p) else
                 "Vicepresidente" if junto and junto[1] == "vicepresident" else
                 "Secretario" if junto else "Integrante")
        out.append((p["nombre"], cargo))
    return sorted(out, key=lambda x: ("Presidente", "Vicepresidente", "Secretario", "Integrante").index(x[1]))


def preside_acta(texto: str, fecha: str, gente: list[dict]) -> str | None:
    """Quien presidio la sesion del dia `fecha`, si el acta es de ese dia ("lunes 9 de
    noviembre de 2026 ... bajo la presidencia de la diputada X"). None si no calza."""
    from core.text import norm
    t = " ".join(norm(texto).split())
    a, mes, d = fecha.split("-")
    if f"{int(d)} de {_MESES[int(mes) - 1]} de {a}" not in t[:3000] or not (m := _PRESIDE.search(t)):
        return None
    return next((p["nombre"] for p in gente if _en_texto(m[1] + " ", p)), None)


def _pdf_texto(id_alfresco: str) -> str:
    """Texto de un PDF del Congreso (constancia o acta), guardado en CACHE."""
    cache = CACHE / f"asistencia_{id_alfresco}.txt"
    if not cache.exists():
        import io

        import pypdf

        from core.http import session
        pdf = session(reintentos=1).get(_ASIST.format(id_alfresco), timeout=60).content
        CACHE.mkdir(parents=True, exist_ok=True)
        cache.write_text("\n".join(pg.extract_text() or "" for pg in pypdf.PdfReader(io.BytesIO(pdf)).pages), encoding="utf-8")
    return cache.read_text(encoding="utf-8")


def contexto(tipo: str, titulo: str | None, fecha: str | None) -> dict:
    """Lo que se sabe de la sesion antes de oirla: camara, integrantes de la comision con su
    cargo (constancia de asistencia de esa sesion o, si no hay, la ultima de la comision) e
    invitados (texto de la agenda). {} si no calza una sesion. Nunca falla."""
    from datetime import date, timedelta

    from congreso_live import agenda_preview as ap
    from consultas.integrantes import integrantes
    from core.db import db_path
    from core.text import norm
    ctx: dict = {}
    try:
        dias = [d for d in (ap._fecha_del_titulo(titulo), fecha) if d]
        dias += [(date.fromisoformat(d) - timedelta(days=1)).isoformat() for d in dias]
        for d in dict.fromkeys(dias):
            if texto := ap.agenda_texto(tipo, titulo or "", d):
                ctx["agenda"] = texto[:2500]
                break
        if tipo.endswith("(EC)") or not tipo.startswith("Comision:") or not db_path("proyectos.db").exists():
            return ctx
        conn = sqlite3.connect(f"file:{db_path('proyectos.db')}?mode=ro", uri=True)
        try:
            camara = ap._camara_de_titulo(titulo) or next(
                (c for d in dias if (c := ap.camara_de_agenda(conn, tipo, titulo, d))), None)
            if not camara:
                return ctx
            ctx["camara"] = camara.lower()
            kw = norm(tipo.split(":", 1)[1])
            filas = [(s, f, a) for n, s, f, a in conn.execute(
                "SELECT nombre_comision, id_sesion, fecha, id_alfresco_asist FROM sesiones WHERE camara = ? "
                "ORDER BY fecha DESC", (camara,)) if kw in norm(n)]
        finally:
            conn.close()
        gente = [p for p in integrantes() if p["pais"] == "PE" and p["camara"] == ctx["camara"]]
        # constancia de esa sesion si existe; si no, la mas reciente (la comision no cambia en el año)
        con_asist = [(f, a) for _, f, a in filas if a]
        asist = next((a for f, a in con_asist if f in dias), con_asist[0][1] if con_asist else None)
        if asist:
            ctx["miembros"] = miembros(_pdf_texto(asist), gente)
        if not ctx.get("miembros") and filas:
            # sin constancia (Salud y Energia de Diputados nunca la publican) o escaneada: el acta
            # anterior que trae la sesion en el portal ("Diputados titulares asistentes: ...")
            # la de esa sesion primero; muchas no adjuntan acta anterior, se prueban las previas
            from sesiones import api
            for sesion in list(dict.fromkeys([s for s, f, _ in filas if f in dias] + [s for s, _, _ in filas]))[:6]:
                actas = (api.ApiClient().get_sesion(sesion).get("agenda") or {}).get("actasAnteriores") or []
                doc = re.search(r"idDocument=([\w-]+)", actas[0].get("idAlfresco") or "") if actas else None
                if doc:
                    ctx["miembros"] = miembros_acta(_pdf_texto(doc[1]), gente)
                    if ctx["miembros"]:
                        break
        # quien presidio ESA sesion: el acta sale en la sesion siguiente (~1 semana despues).
        # Sin acta los turnos quedan "Presidencia" y reparar_presidencia() los completa luego:
        # el presidente de la lista no sirve, a veces preside el vicepresidente
        if fecha:
            from sesiones import api
            for sesion in [s for s, f, _ in reversed(filas) if f > fecha][:2]:
                for acta in (api.ApiClient().get_sesion(sesion).get("agenda") or {}).get("actasAnteriores") or []:
                    doc = re.search(r"idDocument=([\w-]+)", acta.get("idAlfresco") or "")
                    if doc and (quien := preside_acta(_pdf_texto(doc[1]), fecha, gente)):
                        ctx["preside"] = quien
                        break
                if ctx.get("preside"):
                    break
    except Exception as e:
        print(f"[oradores] contexto de {tipo}: {str(e)[:150]}")
    return ctx


def _prompt(ts: list[dict], desde: int, gente: list[str], tipo: str, ctx: dict | None = None) -> str:
    corto = lambda t: t if len(t) < 700 else t[:450] + " [...] " + t[-250:]
    texto = "\n\n".join(f"[{desde + i}] VOZ {t['voz']} {hora(t['ini'])}\n{corto(t['texto'])}" for i, t in enumerate(ts))
    return f"""Transcripcion automatica de una sesion ({tipo}) separada en turnos numerados. La etiqueta de VOZ
la pone un programa que separa voces y FALLA a veces: puede juntar a dos personas o partir a una. Usala solo
como pista. La transcripcion escribe mal apellidos.

Para CADA turno di quien habla. Quien conduce la sesion es "Presidencia"; quien toma lista o lee la votacion es
"Secretaria tecnica". Invitados: su cargo (ej. "Ministro de Comercio Exterior y Turismo", "Directora general").
Un legislador SOLO si hay pista fuerte: le dieron la palabra por su nombre al final del turno anterior, se
presenta, o le agradecen por su nombre al inicio del turno siguiente. Entonces copia su nombre EXACTO de esta
lista y ningun otro: {"; ".join(gente)}
Sin pista fuerte: "desconocido". No adivines por el tema.{_extra(ctx or {}, gente)}

Turnos:
{texto}"""


def _extra(ctx: dict, gente: list[str]) -> str:
    from consultas.integrantes import integrantes
    info = {p["nombre"]: p for p in integrantes()}
    out = ""
    if ctx.get("miembros"):
        out += ("\n\nINTEGRANTES DE ESTA COMISION (los legisladores que mas hablan): " + "; ".join(
            f"{n} ({c}, {info.get(n, {}).get('bancada') or '-'}, {info.get(n, {}).get('region') or '-'})" for n, c in ctx["miembros"])
            + "\nTambien es pista fuerte que un integrante diga su region o su bancada y solo uno de esta lista calce.")
    if ctx.get("agenda"):
        out += ("\n\nAGENDA DE LA SESION (invitados con nombre y cargo):\n" + ctx["agenda"]
                + "\nSi un invitado de la agenda habla (se presenta o le dan la palabra), escribe \"Nombre Apellido, cargo\" como sale aqui.")
    return out


_ESQ = {"type": "array", "items": {"type": "object", "properties": {
    "turno": {"type": "integer"}, "quien": {"type": "string"}}, "required": ["turno", "quien"]}}


def nombrar(ts: list[dict], tipo: str, generar=None, espera: int = 65, ctx: dict | None = None) -> list[dict]:
    """Agrega "quien" a cada turno ("" = sin identificar). Nunca falla: si Gemma no
    responde, esos turnos quedan con "pendiente" y renombrar() los retoma despues.
    Solo pide los bloques que tienen turnos sin nombre o pendientes."""
    from core import llm
    generar = generar or (lambda p: llm.generar(p, modelo=llm.GEMMA, json=True, schema=_ESQ, respaldo=False))
    from core.text import norm
    ctx = ctx or {}
    gente = _gente(tipo, ctx.get("camara"))
    lista = set(gente)
    agenda = norm(ctx.get("agenda", ""))
    for i in range(0, len(ts), POR_LLAMADA):
        bloque = ts[i:i + POR_LLAMADA]
        if all("quien" in t and not t.get("pendiente") for t in bloque):
            continue
        desde = max(0, i - 2)  # dos turnos de antes: ahi suelen dar la palabra
        quien = None
        if espera and i:
            time.sleep(PAUSA)
        for intento in (1, 2, 3):  # el cupo de Gemma es por minuto: esperar uno y reintentar
            try:
                # raw_decode: a veces Gemma agrega texto despues del JSON ("Extra data")
                quien = {x["turno"]: str(x.get("quien") or "").strip()
                         for x in json.JSONDecoder().raw_decode(generar(_prompt(ts[desde:i + POR_LLAMADA], desde, gente, tipo, ctx)).strip())[0]
                         if isinstance(x, dict) and isinstance(x.get("turno"), int) and x["turno"] >= i}
                break
            except Exception as e:
                print(f"[oradores] Gemma fallo en turnos {i}+ (intento {intento}): {str(e)[:150]}")
                if intento < 3 and espera:
                    time.sleep(espera)
        for n, t in enumerate(bloque, start=i):
            if quien is None:
                t.setdefault("quien", "")
                t["pendiente"] = True
                continue
            t.pop("pendiente", None)
            q = quien.get(n, "")
            legislador = q in lista
            # invitado con nombre: vale si su apellido sale en la agenda ("Maritza Canales, ministra de ...")
            invitado = not legislador and bool(agenda) and any(
                len(w) >= 5 and w in agenda.split() for w in norm(q.split(",")[0]).split()[1:])
            if q.lower() in ("desconocido", "") or ("," in q and not legislador and not invitado):
                q = ""  # vacio o nombre que no esta en la lista: inventado
            elif legislador and len(t["texto"].split()) < 6:
                q = ""  # "a favor" suelto: el voto ya sale de las actas
            elif not legislador and not invitado and not any(c in q.lower() for c in CARGOS):
                q = ""  # ni de la lista ni un cargo: no se confia
            elif q.lower().startswith("presidencia"):
                t["rol"] = "Presidencia"  # reparar_presidencia() pone el nombre cuando sale el acta
                q = ctx.get("preside") or "Presidencia"
            t["quien"] = q
    return propagar(_un_nombre(ts))


def _un_nombre(ts: list[dict]) -> list[dict]:
    """Un invitado, un nombre: "Nakazaki Servigón, César Augusto" y "Nakazaki Servigón, César
    Augusto, miembro del Consejo..." quedan con la forma mas larga (la que trae el cargo)."""
    from core.text import norm
    largo: dict[str, str] = {}
    for t in ts:
        if q := t.get("quien"):
            k = norm(q.split(",")[0])
            if len(q) > len(largo.get(k, "")):
                largo[k] = q
    for t in ts:
        if t.get("quien"):
            t["quien"] = largo[norm(t["quien"].split(",")[0])]
    return ts


def reparar_presidencia(conn: sqlite3.Connection, dias: int = 30) -> int:
    """Pone nombre a los turnos "Presidencia" de comisiones PE de los ultimos `dias` cuando
    el acta de esa sesion ya salio (en la sesion siguiente). Sin Gemma. Devuelve cuantas."""
    init_schema(conn)
    hechas = 0
    for vid, turnos_json, tipo, titulo, fecha in conn.execute(
            """SELECT u.video_id, u.turnos, t.tipo, t.titulo, t.fecha FROM sesiones_turnos u
               JOIN sesiones_transcripciones t USING (video_id)
               WHERE t.tipo LIKE 'Comision:%' AND t.tipo NOT LIKE '%(EC)' AND t.fecha >= date('now', ?)
                 AND u.turnos LIKE '%"quien": "Presidencia"%'""", (f"-{dias} days",)).fetchall():
        if not (quien := contexto(tipo, titulo, fecha).get("preside")):
            continue
        ts = json.loads(turnos_json)
        for t in ts:
            if t.get("quien") == "Presidencia":
                t["quien"], t["rol"] = quien, "Presidencia"
        conn.execute("UPDATE sesiones_turnos SET turnos = ? WHERE video_id = ?", (json.dumps(ts, ensure_ascii=False), vid))
        conn.commit()
        hechas += 1
        print(f"[oradores] {vid}: presidio {quien} (acta)")
    return hechas


def propagar(ts: list[dict]) -> list[dict]:
    """Turnos sin nombre de una voz que ya se nombro al menos 2 veces, y al 80% o mas
    con el mismo nombre, reciben ese nombre. Medido sobre 106 sesiones (dic 2026):
    acierta 97% y baja lo sin identificar en PE de 38% a 32%. Los "a favor" sueltos
    (menos de 6 palabras) no se tocan, igual que en nombrar()."""
    from collections import Counter
    por: dict[int, Counter] = {}
    for t in ts:
        if t.get("quien") and t["voz"] >= 0:
            por.setdefault(t["voz"], Counter())[t["quien"]] += 1
    for t in ts:
        cn = por.get(t["voz"])
        if t.get("quien") or t.get("pendiente") or not cn or len(t["texto"].split()) < 6:
            continue
        nombre, n = cn.most_common(1)[0]
        if n >= 2 and n / sum(cn.values()) >= 0.8:
            t["quien"] = nombre
    return ts



def renombrar(conn: sqlite3.Connection) -> int:
    """Nombra los turnos que quedaron pendientes (Gemma sin cupo). No baja audio."""
    init_schema(conn)
    hechas = 0
    for vid, turnos_json, tipo, titulo, fecha in conn.execute(
            """SELECT u.video_id, u.turnos, t.tipo, t.titulo, t.fecha FROM sesiones_turnos u
               JOIN sesiones_transcripciones t USING (video_id)
               WHERE u.turnos LIKE '%"pendiente": true%'""").fetchall():
        ts = nombrar(json.loads(turnos_json), tipo, ctx=contexto(tipo, titulo, fecha))
        conn.execute("UPDATE sesiones_turnos SET turnos = ? WHERE video_id = ?",
                     (json.dumps(ts, ensure_ascii=False), vid))
        conn.commit()
        faltan = sum(1 for t in ts if t.get("pendiente"))
        hechas += not faltan
        print(f"[oradores] {vid}: renombrado, {faltan} turnos siguen pendientes")
    return hechas


def hora(s: int) -> str:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def como_texto(ts: list[dict]) -> str:
    """Los turnos legibles: "Nombre (0:19:39)" y su texto, separados por linea en blanco."""
    return "\n\n".join(f"{t['quien'] or 'Sin identificar'} ({hora(t['ini'])})\n{t['texto']}" for t in ts)


def procesar(conn: sqlite3.Connection, video_id: str, tipo: str, audio, frases: list[dict]) -> int:
    """Separa voces, arma turnos, los nombra y los guarda. Devuelve cuantos turnos."""
    import numpy as np
    if not hasattr(audio, "dtype"):
        audio = _leer_wav(audio)
    titulo, fecha = conn.execute("SELECT titulo, fecha FROM sesiones_transcripciones WHERE video_id = ?",
                                 (video_id,)).fetchone() or (None, None)
    ts = nombrar(turnos(frases, voces(np.asarray(audio, dtype=np.float32))), tipo, ctx=contexto(tipo, titulo, fecha))
    init_schema(conn)
    conn.execute("INSERT OR REPLACE INTO sesiones_turnos VALUES (?,?,datetime('now'))",
                 (video_id, json.dumps(ts, ensure_ascii=False)))
    conn.commit()
    return len(ts)


def _leer_wav(path) -> "np.ndarray":
    import wave

    import numpy as np
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


def pendientes(max_min: float = 150, dias: int = 10, db_path=None) -> int:
    """Sesiones de los ultimos `dias` sin turnos (las transcritas en vivo): baja el audio,
    transcribe con hora y procesa, hasta `max_min` minutos. Las mas nuevas primero."""
    from congreso_live.facebook_ec import url_video
    from congreso_live.live_transcribe import cargar_whisper, descargar_audio_completo, transcribir_audio
    from congreso_live.transcripciones import _find_db_path
    conn = sqlite3.connect(str(db_path or _find_db_path()), timeout=30)
    init_schema(conn)
    renombrar(conn)
    reparar_presidencia(conn)
    filas = conn.execute(
        """SELECT video_id, tipo FROM sesiones_transcripciones t
           WHERE fecha >= date('now', ?) AND duracion_seg >= 600 AND tipo NOT LIKE 'Entrevista%'
             AND video_id NOT IN (SELECT video_id FROM sesiones_turnos)
           ORDER BY fecha DESC, tipo NOT LIKE '%(EC)'""", (f"-{dias} days",)).fetchall()
    print(f"[oradores] {len(filas)} sesiones sin turnos")
    t0, hechas, modelo = time.time(), 0, None
    for vid, tipo in filas:
        if (time.time() - t0) / 60 > max_min:
            break
        wav = descargar_audio_completo(vid, url_video(vid))
        if wav is None:
            print(f"[oradores] {vid}: sin audio")
            continue
        modelo = modelo or cargar_whisper()
        try:
            n = procesar(conn, vid, tipo, wav, transcribir_audio(wav, modelo))
        except Exception as e:
            print(f"[oradores] {vid}: fallo ({str(e)[:200]})")
            continue
        finally:
            wav.unlink(missing_ok=True)
        hechas += 1
        print(f"[oradores] {vid} ({tipo}): {n} turnos, {(time.time() - t0) / 60:.0f} min")
    conn.close()
    return hechas


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["pendientes"]:
        mx = float(sys.argv[sys.argv.index("--max-min") + 1]) if "--max-min" in sys.argv else 150
        print(f"[oradores] {pendientes(mx)} sesiones procesadas")
        raise SystemExit
    fr = [{"start": 0, "end": 2, "text": "Tiene la palabra la diputada Paz."}, {"start": 2, "end": 3, "text": "Gracias."},
          {"start": 3, "end": 9, "text": "Presidente, quiero decir que el proyecto es bueno para mi region."},
          {"start": 9, "end": 10, "text": "A favor."}]
    ts = turnos(fr, [(0, 2.1, 0), (2.1, 9, 1), (9, 10, 2)])
    assert [t["voz"] for t in ts] == [0, 1, 2] and ts[1]["texto"].startswith("Gracias. Presidente"), ts
    import consultas.integrantes as ci
    ci.integrantes = lambda: [{"pais": "PE", "nombre": "PAZ ROJAS, ANA"}]
    resp = json.dumps([{"turno": 0, "quien": "Presidencia"}, {"turno": 1, "quien": "PAZ ROJAS, ANA"},
                       {"turno": 2, "quien": "PAZ ROJAS, ANA"}])
    ts = nombrar(ts, "Comision: Salud", generar=lambda p: resp)
    assert [t["quien"] for t in ts] == ["Presidencia", "PAZ ROJAS, ANA", ""], ts  # "A favor." suelto no se nombra
    ts2 = nombrar([{"voz": 0, "ini": 0, "texto": "uno dos tres cuatro cinco seis siete"}], "Comision: Salud",
                  generar=lambda p: json.dumps([{"turno": 0, "quien": "PEREZ, JUAN"}]))
    assert ts2[0]["quien"] == "", ts2  # no esta en la lista: inventado
    assert como_texto(ts).startswith("Presidencia (0:00:00)\nTiene la palabra")
    ci.integrantes = lambda: [{"pais": "PE", "camara": "diputados", "nombre": "Abensur Pinasco, Jaime Americo"}]
    asis = ("COMISIÓN DE ORDENAMIENTO Y\nSEGUIMIENTO LEGISLATIVO ABENSUR PINASCO, JAIME AMERICO Presidente Fuerza Popular ORDINARIA 2")
    assert miembros(asis, ci.integrantes()) == [("Abensur Pinasco, Jaime Americo", "Presidente")]
    ts3 = nombrar([{"voz": 0, "ini": 0, "texto": "uno dos tres cuatro cinco seis siete"},
                   {"voz": 1, "ini": 9, "texto": "buenos dias soy la ministra de desarrollo e inclusion social"}], "Comision: Salud",
                  generar=lambda p: json.dumps([{"turno": 0, "quien": "Presidencia"}, {"turno": 1, "quien": "Maritza Canales, ministra"}]),
                  ctx={"camara": "diputados", "miembros": [("Abensur Pinasco, Jaime Americo", "Presidente")],
                       "preside": "Abensur Pinasco, Jaime Americo",
                       "agenda": "Presentación de la señora Maritza Ivonne Canales Martínez, ministra de Desarrollo"})
    assert [t["quien"] for t in ts3] == ["Abensur Pinasco, Jaime Americo", "Maritza Canales, ministra"], ts3
    del ts3[0]["quien"]
    assert nombrar(ts3[:1], "Comision: Salud", generar=lambda p: json.dumps([{"turno": 0, "quien": "Presidencia"}]),
                   ctx={"camara": "diputados"})[0]["quien"] == "Presidencia"  # sin acta no se adivina
    gente = [{"nombre": "Paredes Navarro, Yenifer Noelia"}, {"nombre": "Camargo Porta, Raúl Jesús"}]
    acta = ("Lima, martes 2 de diciembre de 2026, bajo la presidencia de la señorita diputada Yenifer Noelia "
            "Paredes Navarro , con la asistencia del señor diputado Raúl Jesús Camargo Porta , vicepresidente")
    assert miembros_acta(acta, gente) == [("Paredes Navarro, Yenifer Noelia", "Presidente"), ("Camargo Porta, Raúl Jesús", "Vicepresidente")]
    assert preside_acta(acta, "2026-12-02", gente) == "Paredes Navarro, Yenifer Noelia"
    assert preside_acta(acta, "2026-12-09", gente) is None  # acta de otro dia
    print("ok")
