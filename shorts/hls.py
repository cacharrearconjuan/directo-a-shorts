"""Listas HLS de un VOD: segmentos con su segundo de inicio, y listas recortadas.

Para leer un trozo de la emisión no se usa «-ss» al abrir la lista: con HLS, ffmpeg salta
a un punto u otro según la versión y según qué pistas se lean, y en una emisión que no
empieza en 0 los tiempos se corren varios segundos (el análisis y el Short dejarían de
cuadrar). En su lugar se escribe una lista con solo los segmentos de ese trozo: ffmpeg la
lee desde el principio, y su segundo 0 es el inicio del primer segmento, que se sabe por
las duraciones (#EXTINF) de la lista completa.
"""
import math
import os
import urllib.parse

from . import red

# Opciones de entrada para leer una lista local cuyos segmentos están en internet
ENTRADA = ["-protocol_whitelist", "file,http,https,tcp,tls,crypto"]


class FalloHLS(Exception):
    pass


class Lista:
    def __init__(self, url, texto):
        self.url = url
        self.local = "://" not in str(url)      # espejo de YouTube ya bajado (o una prueba), no Twitch
        self.terminada = "#EXT-X-ENDLIST" in texto
        self.segmentos = []          # [(inicio, duración, url absoluta)]
        t, dur = 0.0, None
        for linea in texto.splitlines():
            linea = linea.strip()
            if linea.startswith("#X-ORIGEN:"):     # espejo local de un tramo: segundo del VOD en que empieza
                try:
                    t = float(linea.split(":", 1)[1])
                except ValueError:
                    pass
            elif linea.startswith("#EXTINF:"):
                try:
                    dur = float(linea.split(":", 1)[1].split(",", 1)[0])
                except ValueError:
                    dur = None
            elif linea and not linea.startswith("#"):
                if dur is not None and dur > 0:
                    self.segmentos.append((t, dur, urllib.parse.urljoin(url, linea)))
                    t += dur
                dur = None
        if not self.segmentos:
            raise FalloHLS("la lista no trae segmentos (¿es la lista maestra?)")
        self.duracion = t
        self.origen = self.segmentos[0][0]

    def escribir(self, desde, hasta, ruta):
        """Escribe en `ruta` la lista con los segmentos que tocan [desde, hasta) y devuelve el
        segundo del VOD en que empieza su primer segmento."""
        desde = max(0.0, float(desde))
        segs = [s for s in self.segmentos if s[0] + s[1] > desde + 0.001 and s[0] < hasta]
        if not segs:
            raise FalloHLS(f"no hay segmentos entre {desde:.0f} y {hasta:.0f} s")
        lineas = ["#EXTM3U", "#EXT-X-VERSION:3",
                  f"#EXT-X-TARGETDURATION:{max(math.ceil(s[1]) for s in segs)}",
                  "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
        for _, dur, url in segs:
            lineas += [f"#EXTINF:{dur:.3f},", url]
        lineas.append("#EXT-X-ENDLIST")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write("\n".join(lineas) + "\n")
        return segs[0][0]


def cargar(url, timeout=30):
    """Lista de un VOD a partir de su URL (o de un archivo local, para las pruebas)."""
    if isinstance(url, Lista):
        return url
    if "://" in str(url):
        r = red.pedir(url, timeout=timeout)
        if not r.ok or "#EXTM3U" not in r.texto:
            raise FalloHLS(f"no se pudo leer la lista: {r.error or r.status}")
        return Lista(url, r.texto)
    with open(url, encoding="utf-8") as f:
        return Lista(os.path.abspath(url), f.read())
