"""De dónde sale el vídeo de un directo: YouTube (por el proxy solo-YouTube del OMV) o Twitch.

YouTube no deja descargar desde los servidores de GitHub («no eres un bot»), así que se baja por
el proxy de casa (YT_PROXY, dentro de una tailnet aparte que solo deja pasar YouTube). Lo bajado
se trocea en una lista HLS local, y todo lo demás (análisis, fotogramas, montaje) funciona igual
que con Twitch. Los tiempos siguen siendo los del VOD de Twitch: el espejo se desplaza con el
desfase entre las dos emisiones (youtube.alinear_directo), que suele ser de ±1 s.

- Para analizar y proponer ideas: Twitch mientras guarde el directo (7 días): da un fotograma clave
  por segundo en 1080p sin bajar nada ni gastar la conexión de casa. Si Twitch ya no lo tiene, el
  directo entero de YouTube en 720p (a 480p los subtítulos del juego no se leen: el 19-dic salieron
  4 en 3 h, frente a unos 1500 con Twitch), o en 480p si no cabe en el disco.
- Para el Short que se sube: solo el tramo pedido, en 1080p, cortado exacto.
Si no hay proxy, el directo no está en YouTube o algo falla, se usa Twitch como hasta ahora.
Un directo que Twitch ya borró (lo guarda 7 días) y se pidió de YouTube («ytd-<id>») va en tiempos de
YouTube y no tiene Twitch al que volver: sin proxy, o si YouTube no deja, falla con FalloFuente.
"""
import contextlib
import glob
import json
import os
import time
import re
import shutil
import subprocess
import tempfile

from . import red, twitch, youtube

_espejos = {}


class FalloFuente(Exception):
    pass


def proxy():
    return os.environ.get("YT_PROXY", "").strip()


def _ytdlp(args, timeout):
    if not shutil.which("yt-dlp"):
        raise FalloFuente("no hay yt-dlp")
    if not proxy():                                 # nunca a YouTube desde GitHub sin pasar por casa
        raise FalloFuente("falta el proxy de casa (YT_PROXY): no llamo a YouTube sin él")
    cmd = ["yt-dlp", "--proxy", proxy(), "--js-runtimes", "node", "--no-warnings", "--no-progress",
           "--retries", "5", "--fragment-retries", "10", "--concurrent-fragments", "4", *args]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        lineas = ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines()
        errores = [x for x in lineas if x.startswith("ERROR") or "rror" in x[:20]]
        raise FalloFuente(red.sin_urls(" | ".join(errores[-3:])[:600] or (lineas[-1] if lineas else f"código {p.returncode}"))[:400])


def _codec(archivo):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                        "-of", "json", archivo], capture_output=True, text=True, timeout=60)
    try:
        return (json.loads(p.stdout).get("streams") or [{}])[0].get("codec_name", "")
    except ValueError:
        return ""


def _segmentar(archivo, carpeta, origen):
    """Trocea el archivo en una lista HLS local (.ts) que empieza en el segundo `origen` del VOD."""
    m3u8 = os.path.join(carpeta, "lista.m3u8")
    video = ["-c:v", "copy"] if _codec(archivo) == "h264" else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", archivo,
                        *video, "-c:a", "aac", "-b:a", "160k", "-f", "hls", "-hls_time", "6",
                        "-hls_playlist_type", "vod", "-hls_segment_filename", os.path.join(carpeta, "s%05d.ts"),
                        m3u8], capture_output=True, text=True, timeout=3600)
    if p.returncode or not os.path.exists(m3u8):
        raise FalloFuente(f"no se pudo trocear el vídeo: {p.stderr[-200:]}")
    os.remove(archivo)
    with open(m3u8, encoding="utf-8") as f:
        texto = f.read()
    with open(m3u8, "w", encoding="utf-8") as f:
        f.write(texto.replace("#EXTM3U", f"#EXTM3U\n#X-ORIGEN:{origen:.3f}", 1))
    return m3u8


def _tramo_youtube(v, desde=None, hasta=None):
    """(id de YouTube, desfase) del vídeo que contiene el trozo; sin trozo, el directo si es de una pieza."""
    tramos = [t for t in (v.get("yt_tramos") or []) if t[1] is not None]
    if not tramos:
        return None, None
    if desde is None:
        return (tramos[0][0], tramos[0][1]) if len(tramos) == 1 else (None, None)
    for vid, desfase, dur in tramos:
        if 0 <= desde + desfase and hasta + desfase <= (dur or 10 ** 9) + 1:
            return vid, desfase
    return None, None


def alto_analisis(carpeta, segundos, mbit=4.0):
    """720p para analizar el directo entero; 480p si no cabe en el disco (al juntar y al trocear hay dos
    copias a la vez: unos 12 GB para 3 h de 720p60)."""
    try:
        libre = shutil.disk_usage(carpeta).free
    except OSError:
        return 720
    return 720 if libre > (segundos or 0) * mbit * 1e6 / 8 * 2.2 else 480


def espejo(yt_id, desfase, carpeta, desde=None, hasta=None, alto=None, registro=print, respaldo=()):
    """Baja de YouTube (entero o el tramo [desde, hasta) en tiempo de Twitch) y devuelve la lista local.
    `respaldo`: clientes de YouTube que probar si el normal no deja porque YouTube limita la conexión de casa
    («no eres un bot»; el 19-dic «mweb» aún bajaba, en 360p). Solo para mirar, no para el Short que se sube."""
    os.makedirs(carpeta, exist_ok=True)
    alto = alto or (1080 if desde is not None else 720)
    formato = (f"bv*[height<={alto}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={alto}]+ba/b[height<={alto}]/bv*+ba/b")
    args = ["-f", formato, "--merge-output-format", "mp4", "-o", os.path.join(carpeta, "v.%(ext)s")]
    origen = -desfase
    if desde is not None:
        a, b = max(0.0, desde + desfase), hasta + desfase
        args += ["--download-sections", f"*{a:.2f}-{b:.2f}", "--force-keyframes-at-cuts"]
        origen = a - desfase
    else:
        # Entero: más despacio (2 fragmentos a la vez y como mucho 3 MB/s). Bajar un directo de 3 h a 4 hilos
        # fue lo que hizo que YouTube limitara la conexión de casa el 19-dic (lo propuso Gemini)
        args += ["--concurrent-fragments", "2", "--limit-rate", "3M"]
    registro(f"[fuente] YouTube {yt_id} " + (f"{desde:.0f}-{hasta:.0f} s" if desde is not None else "entero")
             + f" a {alto}p por el proxy")
    # Siempre el cliente por defecto de yt-dlp: probado el 19-dic, es el único que da 1080p (tv, web_safari,
    # ios y web solo dan 180p; android_vr y mweb, 360p). Un 403 suele ser pasajero: se espera y se repite.
    url = f"https://www.youtube.com/watch?v={yt_id}"
    tiempo = 5400 if desde is None else 900

    def limpiar():
        for x in glob.glob(os.path.join(carpeta, "v.*")):
            os.remove(x)

    try:
        for intento in range(5):
            try:
                _ytdlp([*args, url], timeout=tiempo)
                break
            except FalloFuente as ex:
                if respaldo and re.search(r"not a bot|page needs to be reloaded", str(ex), re.I):
                    raise                           # limitado: no se le pasa esperando unos minutos
                # 403/429 de googlevideo: suele ser pasajero (varios vídeos a la vez por la misma conexión)
                if intento == 4 or not re.search(r"\b(403|429)\b|Forbidden|Too Many|Error opening input|Server returned|"
                                                 r"Connection (?:reset|refused|timed out)|timed out|HTTP Error 5\d\d|"
                                                 r"Requested format is not available|Only images are available", str(ex)):
                    raise
                espera = (30, 60, 120, 240)[intento]
                registro(f"[fuente] YouTube cortó la descarga ({str(ex)[:80]}); reintento en {espera} s")
                limpiar()
                time.sleep(espera)
    except FalloFuente as ex:
        if not respaldo or not re.search(r"not a bot|page needs to be reloaded|Too Many|\b429\b|"
                                         r"Requested format is not available|Only images are available", str(ex), re.I):
            raise
        ultimo = ex
        for cliente in respaldo:
            registro(f"[fuente] YouTube no deja con el cliente normal ({str(ultimo)[:70]}); pruebo con «{cliente}»")
            limpiar()
            try:
                _ytdlp(["--extractor-args", f"youtube:player_client={cliente}", *args, url], timeout=tiempo)
                break
            except FalloFuente as ex2:
                ultimo = ex2
        else:
            raise ultimo
    hechos = [x for x in glob.glob(os.path.join(carpeta, "v.*")) if not x.endswith(".part")]
    if not hechos:
        raise FalloFuente("yt-dlp no dejó ningún archivo")
    return _segmentar(hechos[0], carpeta, origen)


def urls(conf, vod, v, desde=None, hasta=None, registro=print):
    """{"video", "audio", "fuente"} para ffmpeg. YouTube si se puede; si no, Twitch."""
    solo_yt = youtube.id_directo(vod["id"])         # Twitch ya lo borró: solo está en YouTube
    quiere_yt = (solo_yt or (conf.get("fuente_directos") or "twitch") == "youtube") and proxy()
    if quiere_yt and desde is None and not solo_yt:
        # Para analizar el directo entero, Twitch mientras lo tenga (lo probado: un fotograma clave por
        # segundo en 1080p, sin bajar nada). El Short que se sube sigue saliendo de YouTube.
        try:
            return dict(twitch.urls_hls(vod["id"]), fuente="twitch")
        except (twitch.FalloTwitch, OSError, subprocess.SubprocessError) as ex:
            registro(f"[fuente] Twitch ya no lo da ({str(ex)[:80]}); lo bajo de YouTube")
    if quiere_yt:
        yt_id, desfase = _tramo_youtube(v, desde, hasta)
        if solo_yt and not yt_id:                   # (un tramo que roza el final del vídeo)
            yt_id, desfase = solo_yt, 0.0
        clave = (vod["id"], yt_id, desde, hasta)
        if clave in _espejos:
            return _espejos[clave]
        if yt_id:
            try:
                carpeta = tempfile.mkdtemp(prefix=f"yt_{yt_id}_")
                alto = None
                if desde is None:
                    alto = alto_analisis(carpeta, vod.get("segundos"))
                    with contextlib.suppress(OSError):
                        registro(f"[fuente] disco: {shutil.disk_usage(carpeta).free / 1e9:.0f} GB libres")
                    if alto < 720:
                        registro("[fuente] no cabe en 720p en el disco: lo bajo en 480p")
                lista = espejo(yt_id, desfase, carpeta, desde, hasta, alto=alto, registro=registro)
                _espejos[clave] = {"video": lista, "audio": lista, "fuente": f"youtube:{yt_id}"}
                return _espejos[clave]
            except (FalloFuente, OSError, subprocess.SubprocessError) as ex:
                if solo_yt:
                    if re.search(r"confirm your age|age[- ]restricted|inappropriate for some users", str(ex), re.I):
                        raise FalloFuente("tiene restricción de edad y YouTube no deja bajarlo sin iniciar sesión")
                    raise FalloFuente(f"YouTube no ha dejado bajarlo ({red.sin_urls(ex)[:160]})")
                registro(f"[fuente] YouTube no ha podido ({str(ex)[:160]}); uso Twitch")
        else:
            registro("[fuente] no tengo el directo de YouTube alineado; uso Twitch")
    if solo_yt:
        raise FalloFuente("el proxy de YouTube de casa no responde, y Twitch ya borró este directo")
    u = twitch.urls_hls(vod["id"])
    return dict(u, fuente="twitch")
