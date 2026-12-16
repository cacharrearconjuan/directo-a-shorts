"""Comprobación de tiempos con el ffmpeg de esta máquina (va en el diagnóstico).

Se genera un vídeo HLS sintético que, como puede pasar en Twitch, no empieza en el segundo 0,
con el segundo de cada fotograma dibujado en binario en una franja de arriba. Luego se lee
como lo hace el análisis y se monta un trozo como se monta un Short, y se comprueba que los
dos ponen cada segundo en su sitio. Si un ffmpeg nuevo cambiara su forma de saltar por el
vídeo, aquí se vería antes de publicar nada descuadrado.
"""
import os
import shutil
import subprocess
import tempfile

import numpy as np

from . import hls, montaje, senales

# 8 bloques en la franja de arriba: el bloque k en blanco = bit k del segundo
FUENTE = ("color=c=black:s=320x180:r=10,format=gray,"
          "geq=lum='if(lt(Y\\,30)\\,255*mod(floor(T/pow(2\\,floor(X/40)))\\,2)\\,100)'")


def _segundo(fila, ancho_bloque):
    return sum(int(fila[int((k + 0.5) * ancho_bloque)] > 128) << k for k in range(8))


def tiempos(inicio_emision=8.66):
    tmp = tempfile.mkdtemp(prefix="tiempos_")
    try:
        lista_m3u8 = os.path.join(tmp, "index.m3u8")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", FUENTE,
                        "-f", "lavfi", "-i", "sine=f=440:r=48000", "-t", "60", "-map", "0:v", "-map", "1:a",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-keyint_min", "20",
                        "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k",
                        "-output_ts_offset", str(inicio_emision), "-f", "hls", "-hls_time", "10",
                        "-hls_playlist_type", "vod", "-hls_segment_filename", os.path.join(tmp, "s%03d.ts"),
                        lista_m3u8], check=True, capture_output=True, timeout=300)
        lista = hls.cargar(lista_m3u8)

        # 1. Lectura del análisis (fotogramas clave cada 2 s)
        errores = [abs(t - _segundo(img[20, :, 1], senales.ANCHO / 8))
                   for t, img in senales._leer_trozo(lista, 31, 51)]
        if len(errores) < 8:
            raise RuntimeError(f"el análisis solo leyó {len(errores)} fotogramas")
        if max(errores) > 0.6:
            raise RuntimeError(f"el análisis pone mal los tiempos (hasta {max(errores):.1f} s de error)")

        # 2. Montaje de un Short (corte en el segundo 41)
        sub, ass, salida = (os.path.join(tmp, n) for n in ("t.m3u8", "t.ass", "t.mp4"))
        base = lista.escribir(41.0, 44.0, sub)
        with open(ass, "w", encoding="utf-8") as f:
            f.write(montaje.ass("Prueba", [], 2.0))
        p = subprocess.run(montaje.comando(sub, 41.0 - base, 2.0, ass, salida), capture_output=True, text=True,
                           timeout=300)
        if p.returncode:
            raise RuntimeError(f"el montaje falló: {(p.stderr or '').strip()[-150:]}")
        crudo = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", salida, "-frames:v", "1",
                                "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=120).stdout
        img = np.frombuffer(crudo, np.uint8).reshape(montaje.ALTO, montaje.ANCHO)
        segundo = _segundo(img[montaje.Y_JUEGO + 20], montaje.ANCHO / 8)
        if segundo != 41:
            raise RuntimeError(f"el montaje empieza en el segundo {segundo} en vez del 41")
        return f"análisis y montaje cuadran al segundo (vídeo que empieza en {inicio_emision} s)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
