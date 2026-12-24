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

from . import hls, montaje, red, senales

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
                        lista_m3u8], check=True, capture_output=True, timeout=300, env=red.entorno_minimo())
        lista = hls.cargar(lista_m3u8)

        # 1. Lectura del análisis (fotogramas clave cada 2 s)
        errores = [abs(t - _segundo(img[20, :, 1], senales.ANCHO / 8))
                   for t, img in senales._leer_trozo(lista, 31, 51)]
        if len(errores) < 8:
            raise RuntimeError(f"el análisis solo leyó {len(errores)} fotogramas")
        if max(errores) > 0.6:
            raise RuntimeError(f"el análisis pone mal los tiempos (hasta {max(errores):.1f} s de error)")

        # 2. Montaje de un Short (corte en el segundo 47, a 7 s del principio de su segmento), con un
        #    subtítulo en el primer segundo: el texto quemado tiene que ir con el clip, no con la lista
        #    (hasta el 19-dic salía adelantado y el título se iba antes de acabar: el «-ss» iba después)
        sub, ass, salida = (os.path.join(tmp, n) for n in ("t.m3u8", "t.ass", "t.mp4"))
        base = lista.escribir(47.0, 50.0, sub)
        with open(ass, "w", encoding="utf-8") as f:
            f.write(montaje.ass("Prueba", [{"t0": 0.0, "t1": 0.8, "texto": "SUBTITULO DE PRUEBA"}], 2.0, marca=""))
        p = subprocess.run(montaje.comando(sub, 47.0 - base, 2.0, ass, salida), capture_output=True, text=True,
                           timeout=300, env=red.entorno_minimo())
        if p.returncode:
            raise RuntimeError(f"el montaje falló: {(p.stderr or '').strip()[-150:]}")

        def fotograma(t):
            crudo = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", salida, "-frames:v", "1",
                                    "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=120,
                                   env=red.entorno_minimo()).stdout
            return np.frombuffer(crudo, np.uint8).reshape(montaje.ALTO, montaje.ANCHO)
        primero, ultimo = fotograma(0.0), fotograma(1.8)
        segundo = _segundo(primero[montaje.Y_JUEGO + 20], montaje.ANCHO / 8)
        if segundo != 47:
            raise RuntimeError(f"el montaje empieza en el segundo {segundo} en vez del 47")
        zona_sub = slice(montaje.Y_JUEGO + montaje.ALTO_JUEGO + 20, montaje.Y_JUEGO + montaje.ALTO_JUEGO + 160)
        if primero[zona_sub].max() < 200 or ultimo[zona_sub].max() >= 200:
            raise RuntimeError("los subtítulos quemados no van con el clip (salen a destiempo)")
        if ultimo[300:420].max() < 200:
            raise RuntimeError("el título desaparece antes de acabar el Short")
        return f"análisis, montaje y subtítulos cuadran al segundo (vídeo que empieza en {inicio_emision} s)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
