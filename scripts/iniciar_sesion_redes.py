"""Inicia sesión en X o Facebook para los lectores de redes (MCP "x" y "facebook").

Abre una ventana de navegador; la persona entra con su cuenta a mano (Claude
nunca escribe contraseñas). Al detectar la sesión guarda las cookies en
~/.redes-sesion/<red>.json (fuera del repo) y cierra. Para X además las pasa a
XActions (~/.xactions). Usar una cuenta secundaria: leer con robot va contra
los términos de ambas redes y la cuenta podría bloquearse.

    python -X utf8 scripts/iniciar_sesion_redes.py x
    python -X utf8 scripts/iniciar_sesion_redes.py facebook
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

CARPETA = Path.home() / ".redes-sesion"
XACTIONS_CLI = Path.home() / ".xactions-mcp/node_modules/xactions/src/cli/index.js"
REDES = {  # red -> (página de ingreso, cookie que solo existe con sesión iniciada)
    "x": ("https://x.com/i/flow/login", "auth_token"),
    "facebook": ("https://www.facebook.com/login", "c_user"),
}


def main(red: str) -> None:
    from playwright.sync_api import sync_playwright
    url, cookie = REDES[red]
    CARPETA.mkdir(exist_ok=True)
    destino = CARPETA / f"{red}.json"
    with sync_playwright() as p:
        b = p.chromium.launch(headless=False)
        ctx = b.new_context(locale="es-EC")
        ctx.new_page().goto(url)
        print(f"Inicia sesión en la ventana que se abrió ({red}). Tienes 10 minutos.")
        for _ in range(300):
            if any(c["name"] == cookie for c in ctx.cookies()):
                time.sleep(5)  # deja terminar de cargar para que guarde todas las cookies
                ctx.storage_state(path=str(destino))
                break
            time.sleep(2)
        else:
            b.close()
            sys.exit("No se detectó la sesión. Vuelve a correrlo.")
        b.close()
    print(f"Sesión de {red} guardada en {destino}")
    if red == "x":
        r = subprocess.run(["node", str(XACTIONS_CLI), "login", "--cookies-file", str(destino)],
                           capture_output=True, text=True, encoding="utf-8")
        print(r.stdout.strip() or r.stderr.strip())


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in REDES:
        sys.exit(__doc__)
    main(sys.argv[1])
