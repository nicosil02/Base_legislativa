"""MCP de Facebook: publicaciones de páginas públicas, sin cuenta ni API.

El lector vive en noticias/facebook.py (también lo usa noticias/redes.py).

    python -X utf8 -m noticias.facebook --prueba
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from noticias import facebook  # noqa: E402

mcp = MCPServer("facebook")


@mcp.tool()
async def facebook_publicaciones(pagina: str, desde: str | None = None, maximo: int = 10) -> dict:
    """Publicaciones recientes de una página pública de Facebook, sin iniciar sesión.

    pagina: usuario de la página (ej. 'AgrocalidadEcuador'), URL completa o un
    nombre de facebook_paginas(). desde: 'AAAA-MM-DD' o 'AAAA-MM-DD HH:MM'
    (hora local Ecuador/Perú). Devuelve texto completo, fecha y enlace de cada
    publicación, de la más nueva a la más vieja.
    """
    return await facebook.leer(pagina, desde, maximo)


@mcp.tool()
def facebook_paginas() -> dict[str, dict[str, str]]:
    """Páginas oficiales de Facebook verificadas, agrupadas por país."""
    return facebook.PAGINAS


if __name__ == "__main__":
    mcp.run()
