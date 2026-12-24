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
import threading

from . import red, twitch, youtube
from . import estado as est
from .discreto import Publico

_espejos = {}


class FalloFuente(Exception):
    pass


class Bloqueado(FalloFuente):
    """YouTube ha frenado la conexión de casa y no hay otra fuente: no es un fallo del vídeo, hay que esperar."""


# Lo que ha pasado con YouTube en este trabajo (pausa.al_acabar lo lleva al estado): «bajado» y «bloqueado», cuándo fue la
# última vez (o False). «pausa»: con ella en marcha, los
# directos que Twitch aún tiene salen de Twitch sin preguntar a YouTube. «pedidos» y «tokens»: PO tokens de la última vez
CONEXION = {"bajado": False, "bloqueado": False, "pausa": False, "pedidos": 0, "tokens": 0}


def es_bloqueo(ex):
    """¿YouTube pide demostrar que no se es un robot? (es la conexión de casa, no el vídeo)"""
    return isinstance(ex, Bloqueado) or (isinstance(ex, FalloFuente) and bool(
        re.search(r"not a bot|page needs to be reloaded", str(ex), re.I)))


def proxy():
    return os.environ.get("YT_PROXY", "").strip()


def pot_url():
    """El servidor de PO tokens (bgutil-ytdlp-pot-provider) junto al proxy de casa, si respondió."""
    return os.environ.get("YT_POT_URL", "").strip()


@contextlib.contextmanager
def _puente_pot(destino, stats=None):
    """Puente HTTP en 127.0.0.1 hacia el servidor de PO tokens, solo mientras corre yt-dlp. Quita del cuerpo de cada
    POST el campo «proxy» que el plugin le añade siempre (el --proxy de yt-dlp): en el OMV esa dirección no se alcanza
    desde el contenedor y el tinyproxy solo deja pasar a YouTube; el servidor sale directo por la conexión de casa.
    Hacia el OMV va directo por Tailscale (sin proxy). Nunca registra el token ni la dirección. Da "" si no hay
    `destino`; si no, la URL local que hay que pasarle a yt-dlp. `stats` (dict): pings, pedidos, proxy_quitado,
    tokens_ok."""
    if not destino:
        yield ""
        return
    import http.server
    import urllib.error
    import urllib.request
    if stats is None:
        stats = {}
    for k in ("pings", "pedidos", "proxy_quitado", "tokens_ok"):
        stats.setdefault(k, 0)
    base = destino.rstrip("/")
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    candado = threading.Lock()

    class Puente(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):                  # (nada a stderr: ni rutas ni direcciones)
            pass

        def _reenviar(self, cuerpo=None):
            es_pot = self.path.startswith("/get_pot")
            if es_pot:
                with candado:
                    stats["pedidos"] += 1
            cab = {"Content-Type": self.headers.get("Content-Type") or "application/json"} if cuerpo is not None else {}
            pet = urllib.request.Request(base + self.path, data=cuerpo, headers=cab, method=self.command)
            try:
                with op.open(pet, timeout=45) as r:
                    codigo, datos, tipo = r.status, r.read(), r.headers.get("Content-Type")
            except urllib.error.HTTPError as ex:
                codigo, datos, tipo = ex.code, ex.read() or b"{}", ex.headers.get("Content-Type") if ex.headers else None
            except Exception:  # noqa: BLE001  (OMV inalcanzable: yt-dlp sigue sin PO token)
                codigo, datos, tipo = 502, b"{}", "application/json"
            if es_pot and codigo == 200:
                try:
                    token = (json.loads(datos) or {}).get("poToken")
                except (ValueError, AttributeError):
                    token = None
                if isinstance(token, str) and token.strip():
                    with candado:
                        stats["tokens_ok"] += 1
            self.send_response(codigo)
            self.send_header("Content-Type", tipo or "application/json")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def _ruta_valida(self):
            if self.path.split("?")[0] in ("/ping", "/get_pot"):
                return True
            self.send_response(404)                 # (solo lo que usa el plugin)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def do_GET(self):
            if not self._ruta_valida():
                return
            if self.path.startswith("/ping"):           # (el plugin cargó y llegó al puente)
                with candado:
                    stats["pings"] += 1
            self._reenviar()

        def do_POST(self):
            if not self._ruta_valida():
                return
            try:
                largo = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                largo = -1
            if not 0 <= largo <= 1024 * 1024:       # (como mucho 1 MB)
                self.close_connection = True
                self.send_response(413)
                self.send_header("Connection", "close")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            cuerpo = self.rfile.read(largo)
            try:
                datos = json.loads(cuerpo or b"null")
            except ValueError:
                datos = None
            if isinstance(datos, dict) and "proxy" in datos:
                datos.pop("proxy")
                with candado:
                    stats["proxy_quitado"] += 1
                cuerpo = json.dumps(datos).encode("utf-8")
            self._reenviar(cuerpo)

    class Servidor(http.server.ThreadingHTTPServer):
        daemon_threads = True

    srv = Servidor(("127.0.0.1", 0), Puente)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def lineas_pot(texto, maximo=6):
    """De la salida de `yt-dlp -v`, solo las líneas de PO tokens, sin direcciones ni nada con pinta de token."""
    out = []
    for linea in (texto or "").splitlines():
        if "PO Token Providers:" in linea or "[pot" in linea:
            linea = re.sub(r"[A-Za-z0-9_-]{32,}", "<token>", red.sin_urls(linea.strip()))
            out.append(linea[:200])
            if len(out) >= maximo:
                break
    return out


def _ytdlp(args, timeout, stats_pot=None):
    """yt-dlp siempre por el proxy de casa (y, si está, con PO tokens por el puente local); el proceso terminado.
    FalloFuente si falla, sin el comando (lleva el proxy y el servidor de PO tokens)."""
    if not shutil.which("yt-dlp"):
        raise FalloFuente("no hay yt-dlp")
    if not proxy():                                 # nunca a YouTube desde GitHub sin pasar por casa
        raise FalloFuente("falta el proxy de casa (YT_PROXY): no llamo a YouTube sin él")
    cmd = ["yt-dlp", "--proxy", proxy(), "--js-runtimes", "node", "--no-warnings", "--no-progress",
           "--retries", "5", "--fragment-retries", "10",
           # Sin prisa, para no disparar el bloqueo de la conexión de casa: 2 s entre peticiones y 2 fragmentos a la vez
           "--sleep-requests", "2", "--concurrent-fragments", "2"]
    stats_pot = {} if stats_pot is None else stats_pot
    try:
        # (PO tokens por el puente local, que quita el «proxy» del cuerpo; yt-dlp sigue con --proxy para YouTube)
        with _puente_pot(pot_url(), stats_pot) as pot_local:
            if pot_local:
                cmd += ["--extractor-args", f"youtubepot-bgutilhttp:base_url={pot_local}"]
            args = list(args)
            if args and args[-1].startswith("https://"):   # (la dirección, tras «--»: nunca se lee como opción)
                args = args[:-1] + ["--", args[-1]]
            p = subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout,
                               env=red.entorno_minimo())   # (sin los secretos del paso)
    except subprocess.TimeoutExpired:
        raise FalloFuente("tiempo agotado en yt-dlp") from None
    finally:
        CONEXION.update(pedidos=stats_pot.get("pedidos", 0), tokens=stats_pot.get("tokens_ok", 0))
    if p.returncode:
        lineas = ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines()
        errores = [x for x in lineas if x.startswith("ERROR") or "rror" in x[:20]]
        raise FalloFuente(red.sin_urls(" | ".join(errores[-3:])[:600] or (lineas[-1] if lineas else f"código {p.returncode}"))[:400])
    return p


def _codec(archivo):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                        "-of", "json", archivo], capture_output=True, text=True, env=red.entorno_minimo(), timeout=60)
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
                        m3u8], capture_output=True, text=True, env=red.entorno_minimo(), timeout=3600)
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
    («no eres un bot»). Solo para mirar, nunca para el Short que se sube: «mweb» no pasa de 360p, tampoco con PO token
    (medido el 24-dic). Para ese, si YouTube bloquea, se espera (pausa.py)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(yt_id or "")):
        raise FalloFuente("eso no es un id de vídeo de YouTube")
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
        # Entero: además, como mucho a 3 MB/s. Bajar un directo de 3 h a 4 hilos fue lo que hizo que YouTube limitara
        # la conexión de casa el 19-dic (lo propuso Gemini)
        args += ["--limit-rate", "3M"]
    registro(f"[fuente] YouTube {yt_id} " + (f"{desde:.0f}-{hasta:.0f} s" if desde is not None else "entero")
             + f" a {alto}p por el proxy")
    # Siempre el cliente por defecto de yt-dlp: probado el 19-dic, es el único que da 1080p (tv, web_safari,
    # ios y web solo dan 180p; android_vr y mweb, 360p). Un 403 suele ser pasajero: se espera y se repite.
    url = f"https://www.youtube.com/watch?v={yt_id}"
    tiempo = 5400 if desde is None else 900

    def limpiar():
        for x in glob.glob(os.path.join(carpeta, "v.*")):
            os.remove(x)
    cliente, empieza = "normal", time.monotonic()

    def tokens():
        return f"PO tokens: pedidos {CONEXION['pedidos']}, obtenidos {CONEXION['tokens']}"

    try:
        for intento in range(5):
            try:
                _ytdlp([*args, url], timeout=tiempo)
                break
            except FalloFuente as ex:
                if es_bloqueo(ex):                  # no se le pasa esperando unos minutos
                    CONEXION["bloqueado"] = est.ahora()
                    registro(Publico(f"[fuente] YouTube limita la conexión de casa con el cliente normal ({tokens()})"))
                    raise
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
    if cliente == "normal":
        CONEXION.update(bajado=est.ahora(), bloqueado=False)
    with contextlib.suppress(OSError, subprocess.SubprocessError):   # (solo para el registro)
        codec, altura = _codec_y_alto(hechos[0])
        registro(Publico(f"[fuente] bajado con el cliente {cliente}: {codec or '?'} {altura}p en "
                         f"{time.monotonic() - empieza:.0f} s ({tokens()})"))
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
    bloqueado = False
    if quiere_yt and CONEXION["pausa"]:             # (en pausa no se le pide nada a YouTube)
        if solo_yt:
            raise Bloqueado("YouTube limita la conexión de casa y Twitch ya borró este directo")
        quiere_yt, bloqueado = False, True
        registro("[fuente] YouTube está en pausa; uso Twitch")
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
                bloqueado = es_bloqueo(ex)
                if solo_yt:
                    if bloqueado:
                        raise Bloqueado("YouTube limita la conexión de casa y Twitch ya borró este directo") from None
                    if re.search(r"confirm your age|age[- ]restricted|inappropriate for some users", str(ex), re.I):
                        raise FalloFuente("tiene restricción de edad y YouTube no deja bajarlo sin iniciar sesión")
                    raise FalloFuente(f"YouTube no ha dejado bajarlo ({red.sin_urls(ex)[:160]})")
                registro(f"[fuente] YouTube no ha podido ({str(ex)[:160]}); uso Twitch")
        else:
            registro("[fuente] no tengo el directo de YouTube alineado; uso Twitch")
    if solo_yt:
        raise FalloFuente("el proxy de YouTube de casa no responde, y Twitch ya borró este directo")
    try:
        u = twitch.urls_hls(vod["id"])
    except (twitch.FalloTwitch, OSError, subprocess.SubprocessError):
        if bloqueado:
            raise Bloqueado("YouTube limita la conexión de casa y Twitch no da este directo") from None
        raise
    return dict(u, fuente="twitch")


def _pot_directo(ruta, cuerpo=None, timeout=10):
    """(código HTTP, cuerpo) del servidor de PO tokens, directo por Tailscale (sin proxy). Sin la dirección en los
    errores: solo el tipo."""
    import urllib.error
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    pet = urllib.request.Request(pot_url().rstrip("/") + ruta, data=cuerpo, method="POST" if cuerpo is not None else "GET",
                                 headers={"Content-Type": "application/json"} if cuerpo is not None else {})
    try:
        with op.open(pet, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.read() or b""
    except Exception as ex:  # noqa: BLE001
        return type(ex).__name__, b""


# Calidad de un Short que se sube: de 720p a 1080p y nada más (sin «/b» final: si no la hay, yt-dlp falla sin bajar nada)
FORMATO_720 = "bv*[height>=720][height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height>=720][height<=1080]+ba"


def _alturas(texto):
    """De la tabla de `yt-dlp -F`: (altura máxima, altura máxima en avc1); 0 si no hay. Sin las miniaturas (mhtml)."""
    alto = avc = 0
    for linea in (texto or "").splitlines():
        m = re.match(r"\S+\s+(\w+)\s+(\d{2,5})x(\d{2,5})\b", linea)
        if m and m.group(1) != "mhtml":
            alto = max(alto, int(m.group(3)))
            if "avc1" in linea:
                avc = max(avc, int(m.group(3)))
    return alto, avc


def _codec_y_alto(archivo):
    """(códec, altura) del vídeo, con ffprobe; ("", 0) si no se puede leer."""
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,height",
                        "-of", "json", archivo], capture_output=True, text=True, env=red.entorno_minimo(), timeout=60)
    try:
        s = (json.loads(p.stdout).get("streams") or [{}])[0]
        return s.get("codec_name") or "", int(s.get("height") or 0)
    except (ValueError, AttributeError, TypeError):
        return "", 0


def medir_mweb(video, stats, registro=print):
    """Qué resolución da «mweb» con PO token: la que dice la lista de formatos y la que baja de verdad, con 10 s
    cortados como al montar un Short. Solo mide: no cambia nada y un mal resultado no es un fallo de la prueba. `stats`:
    las cuentas de _puente_pot (se suman). Nunca escribe direcciones ni tokens."""
    url = f"https://www.youtube.com/watch?v={video}"
    cliente = ["--extractor-args", "youtube:player_client=mweb"]

    def con_token(antes):                           # (si en esa petición no hubo token, no se dice que lo hubo)
        return "con token" if stats.get("tokens_ok", 0) > antes else "SIN token"
    antes = stats.get("tokens_ok", 0)
    try:
        p = _ytdlp([*cliente, "-F", url], timeout=120, stats_pot=stats)
        alto, avc = _alturas(p.stdout)
        registro(f"{'✅' if alto >= 720 else '⚠️'} mweb {con_token(antes)}: " + (
            f"máx {alto}p (avc1: {f'sí, hasta {avc}p' if avc else 'no'})" if alto else "ningún formato de vídeo"))
    except (FalloFuente, OSError, subprocess.SubprocessError) as ex:
        registro(f"⚠️ mweb {con_token(antes)}: no da la lista de formatos ({red.sin_urls(ex)[:200]})")
    antes = stats.get("tokens_ok", 0)
    carpeta = tempfile.mkdtemp(prefix="medir_")
    try:
        _ytdlp(["-f", FORMATO_720, "--merge-output-format", "mp4", "-o", os.path.join(carpeta, "v.%(ext)s"),
                "--download-sections", "*00:00:30-00:00:40", "--force-keyframes-at-cuts", *cliente, url],
               timeout=300, stats_pot=stats)
        hechos = [x for x in glob.glob(os.path.join(carpeta, "v.*")) if not x.endswith(".part")]
        codec, alto = _codec_y_alto(hechos[0]) if hechos else ("", 0)
        if alto >= 720:
            registro(f"✅ mweb {con_token(antes)}: baja 10 s como al montar ({codec}, {alto}p)")
        else:
            registro(f"⚠️ mweb {con_token(antes)}: no vale para un Short ("
                     + (f"{codec}, {alto}p" if alto else "yt-dlp no dejó ningún vídeo") + ")")
    except (FalloFuente, OSError, subprocess.SubprocessError) as ex:
        registro(f"⚠️ mweb {con_token(antes)}: no baja 10 s a 720p o más ({red.sin_urls(ex)[:200]})")
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)


def comprobar_pot(video="", registro=print):
    """Prueba de los PO tokens (modo «proxy» del workflow): /ping, un token de verdad con POST /get_pot {} y, por el
    proxy, yt-dlp sin descargar con el cliente mweb (que sí pide token) y -v filtrado. Con un vídeo concreto mide,
    además, qué resolución da ese cliente (medir_mweb). Nunca escribe la dirección ni el token. True si todo bien (o
    solo avisos)."""
    if not pot_url():
        registro("⚠️ PO tokens: el servidor (puerto 4416) no respondió al entrar; se sigue sin PO token")
        return True
    codigo = None
    for intento in range(2):
        codigo, _ = _pot_directo("/ping")
        if codigo == 200:
            break
        if intento == 0:
            time.sleep(5)
    if codigo != 200:
        registro(f"❌ PO tokens: /ping no responde ({codigo})")
        return False
    codigo, cuerpo = _pot_directo("/get_pot", b"{}", timeout=30)
    try:
        token = (json.loads(cuerpo or b"{}") or {}).get("poToken") if codigo == 200 else None
    except (ValueError, AttributeError):
        token = None
    if not (isinstance(token, str) and token.strip()):
        motivo = f"HTTP {codigo}" if codigo != 200 else "respuesta sin poToken"
        registro(f"❌ PO tokens: /ping 200, pero /get_pot falla ({motivo})")
        return False
    registro("✅ PO tokens: pot-provider listo (token generado)")
    if video and not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        registro("❌ yt-dlp + PO token: el vídeo no es un id de YouTube")
        return False
    url = f"https://www.youtube.com/watch?v={video}" if video else "https://www.youtube.com/@DirectoconJuan/videos"
    stats = {}
    try:
        p = _ytdlp(["-f", "ba/b[height<=360]", "--skip-download", "--playlist-items", "1",
                    "--extractor-args", "youtube:player_client=mweb", "-v", url], timeout=120, stats_pot=stats)
    except FalloFuente as ex:
        registro(f"❌ yt-dlp + PO token (sin descargar): {str(ex)[:200]}")
        return False
    lineas = lineas_pot((p.stderr or "") + "\n" + (p.stdout or ""))
    texto = (f"yt-dlp + PO token (sin descargar, mweb): pings: {stats.get('pings', 0)}, PO tokens pedidos: "
             f"{stats.get('pedidos', 0)}, proxy quitado: {stats.get('proxy_quitado', 0)}, obtenidos: "
             f"{stats.get('tokens_ok', 0)}" + (" | " + " | ".join(lineas) if lineas else " | (sin líneas [pot])"))
    if stats.get("pings", 0) < 1:
        registro("❌ " + texto + " (el plugin no se cargó o no llegó al puente)")
        return False
    registro(("✅ " if stats.get("tokens_ok", 0) >= 1 else "⚠️ ") + texto)
    if video:
        medir_mweb(video, stats, registro)
        registro(f"PO tokens en total: pedidos {stats.get('pedidos', 0)}, obtenidos {stats.get('tokens_ok', 0)}")
    return True
