import runpy


def test_vista_vivo_autochequeo():
    runpy.run_module("congreso_live.vista_vivo", run_name="__main__")
