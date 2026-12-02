from congreso_live.oradores import propagar


def test_propagar_rellena_voz_dominante_y_respeta_cortos():
    t = lambda voz, quien, texto="uno dos tres cuatro cinco seis": {"voz": voz, "quien": quien, "texto": texto}
    ts = propagar([t(1, "Ana Paz"), t(1, "Ana Paz"), t(1, ""), t(1, "", "a favor"), t(2, "Luis"), t(2, "")])
    assert [x["quien"] for x in ts] == ["Ana Paz", "Ana Paz", "Ana Paz", "", "Luis", ""]
