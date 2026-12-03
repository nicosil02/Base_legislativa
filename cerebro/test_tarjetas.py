import runpy


def test_tarjetas_autochequeo():
    runpy.run_module("cerebro.tarjetas", run_name="__main__")
