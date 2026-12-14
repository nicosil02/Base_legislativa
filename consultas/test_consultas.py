from consultas import hora_a_minutos


def test_hora_a_minutos():
    assert [hora_a_minutos(h) for h in ["9:00AM", "12:00AM", "12:00PM", "2:30PM", "14:30", "", None, "x"]] \
        == [540, 0, 720, 870, 870, -1, -1, -1]


def test_bancadas_divididas_y_ausencias():
    import sqlite3
    from consultas.votaciones import bancadas, etiqueta
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE votacion_pleno (id TEXT, camara TEXT, fecha TEXT, hora TEXT, tipo TEXT, asunto TEXT, pl_cod_tipo_parl TEXT, pley_num INT);
        CREATE TABLE voto_pleno_nominal (votacion_id TEXT, congresista TEXT, bancada TEXT, voto TEXT);
        INSERT INTO votacion_pleno VALUES ('a','diputados','2026-12-11','10','votacion','Censura',NULL,NULL),
                                          ('b','diputados','2026-12-11','11','votacion','PL',NULL,NULL);
        INSERT INTO voto_pleno_nominal VALUES ('a','X, A','JP','SI'),('a','Y, B','JP','NO'),('a','Z, C','JP','AUS'),
          ('a','W, D','FP','NO'),('a','V, E','FP','LO'),('b','X, A','JP','SI'),('b','Y, B','JP','SI'),('b','Z, C','JP','SI'),
          ('b','W, D','FP','SI'),('b','V, E','PCO','SI'),('a','U, F','OBRAS','SI');""")
    r = {x["bancada"]: x for x in bancadas(c, "diputados")}
    assert r["Juntos por el Perú"]["divididas"] == 1 and r["Juntos por el Perú"]["pct_no_vota"] == round(100 / 6, 1)
    assert r["Fuerza Popular"]["divididas"] == 0 and r["Fuerza Popular"]["pct_no_vota"] == 0  # licencia no cuenta
    assert r["Partido Cívico Obras"]["votaciones"] == 2  # PCO y OBRAS son la misma bancada
    assert etiqueta("FP") == "Fuerza Popular / derecha / oficialismo"


def test_excongresistas_de_wikipedia():
    import importlib.util, pathlib
    ruta = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "excongresistas_wiki.py"
    spec = importlib.util.spec_from_file_location("excongresistas_wiki", ruta)
    w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
    texto = """==[[Periodo 1995|Congreso de 1995 a 2000]]==
{|
|-
|[[Viejo Antiguo Perez]]
|}
==[[Periodo parlamentario 2001-2006|Congreso de 2001 a 2006]]==
{|class="wikitable"
! Congresista
|-align=center
|[[Archivo:Foto.jpg|100px]]
|[[Humberto Requena|Juan Humberto Requena Oliva]]
|[[Archivo:Logo.jpg|50px]]<br>{{small|[[Frente Independiente Moralizador]]}}
|}"""
    assert w.por_periodo(texto) == [{"nombre": "Juan Humberto Requena Oliva", "periodo": "2001-2006"}]


def test_clave_congresista_tolera_actas():
    from consultas import votaciones as v
    v._IDS["senado"] = {i: v._letras(i.split(":")[1]) for i in
                        ("senado:jauregui martinez de aguayo", "senado:armacanqui morales", "senado:velasquez garcia",
                         "senado:velasquez portocarrero", "senado:munante barrios")}
    v.clave_congresista.cache_clear()
    try:
        assert v.clave_congresista("senado", "JÁUREGUI MARTÍNEZ DE") == "senado:jauregui martinez de aguayo"  # cortado
        assert v.clave_congresista("senado", "ARMACANQUIMORALES.") == "senado:armacanqui morales"  # pegado
        assert v.clave_congresista("senado", "MUlilANTE BARRIOS, ALEJANDRO") == "senado:munante barrios"  # OCR
        assert v.clave_congresista("senado", "VELÁSQUEZ") == "senado:velasquez"  # ambiguo: no se adivina
    finally:
        del v._IDS["senado"]
        v.clave_congresista.cache_clear()
