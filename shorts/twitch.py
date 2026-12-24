"""Twitch: lista de emisiones guardadas (VOD) y URLs para leerlas sin descargarlas enteras.

Se usa la API GQL pública de la web de Twitch, sin cuenta (es lo mismo que hace el
reproductor). Si un día cambia, `urls_hls` prueba con yt-dlp.
"""
import json
import time
import re
import shutil
import subprocess
import urllib.parse
from datetime import datetime, timedelta, timezone

from . import red

GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"     # el de la web de Twitch (público)


class FalloTwitch(Exception):
    pass


def _fecha(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def gql(query, timeout=20, intentos=4):
    """Consulta GQL; los «service error» de Twitch suelen ser pasajeros: se repite con espera."""
    for i in range(intentos):
        try:
            return _gql(query, timeout)
        except FalloTwitch as e:
            if i == intentos - 1 or "PersistedQueryNotFound" in str(e):
                raise
            print(f"[twitch] {e}; reintento en {10 * (i + 1)} s")
            time.sleep(10 * (i + 1))


def _gql(query, timeout=20):
    r = red.pedir(GQL, cabeceras={"Client-Id": CLIENT_ID, "Content-Type": "text/plain;charset=UTF-8"},
                  datos=json.dumps({"query": query}).encode(), metodo="POST", timeout=timeout)
    if not r.ok:
        raise FalloTwitch(f"GQL: {r.error or r.status}")
    try:
        j = r.json()
    except ValueError:
        raise FalloTwitch("GQL: respuesta sin JSON")
    if j.get("errors"):
        raise FalloTwitch("GQL: " + "; ".join(str(e.get("message"))[:80] for e in j["errors"][:2]))
    return j.get("data") or {}


def _login(login):
    if not re.fullmatch(r"[A-Za-z0-9_]{2,40}", login or ""):
        raise FalloTwitch("usuario de Twitch no válido")
    return login.lower()


def canal(login, n=10):
    """Emisiones anteriores (más reciente primero) y si el canal está en directo ahora."""
    q = ('query { user(login:"%s") { id stream { id createdAt } '
         'videos(first:%d, type:ARCHIVE, sort:TIME) { edges { node { id title lengthSeconds createdAt '
         'game { name } } } } } }') % (_login(login), int(n))
    d = gql(q).get("user")
    if not d:
        raise FalloTwitch("no existe el usuario de Twitch")
    vods = []
    for e in (d.get("videos") or {}).get("edges") or []:
        nodo = e.get("node") or {}
        if not re.fullmatch(r"[0-9]+", str(nodo.get("id") or "")):
            continue
        vods.append({"id": str(nodo["id"]), "titulo": str(nodo.get("title") or "").strip(),
                     "segundos": int(nodo.get("lengthSeconds") or 0),
                     "creado": nodo.get("createdAt") or "",
                     "juego": ((nodo.get("game") or {}).get("name") or "").strip()})
    directo = d.get("stream") or None
    return {"vods": vods, "en_directo": bool(directo),
            "directo_desde": (directo or {}).get("createdAt") or ""}


def vod(vod_id):
    """Datos de un VOD concreto (para las pruebas con uno que ya no está entre los últimos)."""
    if not re.fullmatch(r"[0-9]+", str(vod_id or "")):
        raise FalloTwitch("id de VOD no válido")
    q = 'query { video(id:"%s") { id title lengthSeconds createdAt game { name } } }' % vod_id
    nodo = gql(q).get("video")
    if not nodo:
        raise FalloTwitch("ese VOD no existe o ya caducó")
    return {"id": str(nodo["id"]), "titulo": str(nodo.get("title") or "").strip(),
            "segundos": int(nodo.get("lengthSeconds") or 0), "creado": nodo.get("createdAt") or "",
            "juego": ((nodo.get("game") or {}).get("name") or "").strip()}


COMENTARIOS = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"   # VideoCommentsByOffsetOrCursor


def chat_vod(vod_id, timeout_total=90, max_paginas=400):
    """[(segundo, texto)] del chat repetido de un VOD (lo mismo que enseña la web al verlo), con la consulta
    guardada de la web, página a página y con un tope de tiempo. Lanza FalloTwitch si Twitch no lo da (pide
    a veces una comprobación de integridad que fuera del navegador no se puede pasar). Los textos solo se
    cuentan: no se guardan ni salen en el registro."""
    if not re.fullmatch(r"[0-9]+", str(vod_id or "")):
        raise FalloTwitch("id de VOD no válido")
    out, cursor, t_fin = [], None, time.time() + timeout_total
    for _ in range(max_paginas):
        variables = {"videoID": str(vod_id), **({"cursor": cursor} if cursor else {"contentOffsetSeconds": 0})}
        cuerpo = [{"operationName": "VideoCommentsByOffsetOrCursor", "variables": variables,
                   "extensions": {"persistedQuery": {"version": 1, "sha256Hash": COMENTARIOS}}}]
        r = red.pedir(GQL, cabeceras={"Client-Id": CLIENT_ID, "Content-Type": "text/plain;charset=UTF-8"},
                      datos=json.dumps(cuerpo).encode(), metodo="POST", timeout=20)
        if not r.ok:
            raise FalloTwitch(f"chat: {r.error or r.status}")
        try:
            j = r.json()
            j = j[0] if isinstance(j, list) else j
        except (ValueError, IndexError):
            raise FalloTwitch("chat: respuesta sin JSON")
        if j.get("errors"):
            raise FalloTwitch("chat: " + "; ".join(str(e.get("message"))[:80] for e in j["errors"][:2]))
        com = (((j.get("data") or {}).get("video") or {}).get("comments")) or {}
        aristas = com.get("edges") or []
        for a in aristas:
            n = a.get("node") or {}
            texto = "".join(str(f.get("text") or "") for f in ((n.get("message") or {}).get("fragments") or []))
            out.append((int(n.get("contentOffsetSeconds") or 0), texto))
        cursor = aristas[-1].get("cursor") if aristas else None
        if not (com.get("pageInfo") or {}).get("hasNextPage") or not cursor or time.time() > t_fin:
            break
    return out


def terminado(vod, info, margen_min=10, espera_min=15, ahora=None):
    """Un VOD está terminado si acabó hace al menos `espera_min` minutos (por si se cortó la
    conexión y el directo sigue en el mismo VOD) y el canal no está en directo con esa misma
    emisión (o el directo de ahora empezó después)."""
    ini_vod = _fecha(vod.get("creado"))
    if not ini_vod:
        return False
    ahora = ahora or datetime.now(timezone.utc)
    fin = ini_vod + timedelta(seconds=int(vod.get("segundos") or 0))
    if (ahora - fin).total_seconds() < espera_min * 60:
        return False
    if not info.get("en_directo"):
        return True
    ini_directo = _fecha(info.get("directo_desde"))
    if not ini_directo:
        return False
    return (ini_directo - ini_vod).total_seconds() > margen_min * 60


def _variantes(m3u8):
    """[(atributos, url)] de una lista maestra HLS."""
    out, attrs = [], None
    for linea in m3u8.splitlines():
        linea = linea.strip()
        if linea.startswith("#EXT-X-STREAM-INF:"):
            attrs = dict(re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', linea.split(":", 1)[1]))
            attrs = {k: v.strip('"') for k, v in attrs.items()}
        elif linea and not linea.startswith("#") and attrs is not None:
            out.append((attrs, linea))
            attrs = None
    return out


def elegir_variantes(m3u8):
    """La de vídeo con más resolución y la de solo audio (si la hay)."""
    video, audio, mejor = None, None, -1
    for attrs, url in _variantes(m3u8):
        if attrs.get("VIDEO") == "audio_only" or ("RESOLUTION" not in attrs and "mp4a" in attrs.get("CODECS", "")
                                                  and "avc" not in attrs.get("CODECS", "")):
            audio = audio or url
            continue
        try:
            alto = int(attrs.get("RESOLUTION", "0x0").split("x")[1])
        except (IndexError, ValueError):
            alto = 0
        if alto > mejor:
            mejor, video = alto, url
    return video, audio


def _urls_gql(vod_id):
    q = ('query { videoPlaybackAccessToken(id:"%s", params:{platform:"web", playerBackend:"mediaplayer", '
         'playerType:"site"}) { value signature } }') % vod_id
    tok = gql(q).get("videoPlaybackAccessToken") or {}
    if not tok.get("value") or not tok.get("signature"):
        raise FalloTwitch("sin permiso de reproducción")
    url = (f"https://usher.ttvnw.net/vod/{vod_id}.m3u8?allow_source=true&allow_audio_only=true"
           f"&player=twitchweb&playlist_include_framerate=true"
           f"&nauth={urllib.parse.quote(tok['value'])}&nauthsig={tok['signature']}")
    r = red.pedir(url, timeout=20)
    if not r.ok or "#EXTM3U" not in r.texto:
        raise FalloTwitch(f"lista HLS: {r.error or r.status}")
    video, audio = elegir_variantes(r.texto)
    if not video:
        raise FalloTwitch("la lista HLS no trae vídeo")
    return {"video": video, "audio": audio or video}


def _urls_ytdlp(vod_id):
    if not shutil.which("yt-dlp"):
        raise FalloTwitch("no hay yt-dlp")
    url = f"https://www.twitch.tv/videos/{vod_id}"
    salida = {}
    for clave, formato in (("video", "bv*/b"), ("audio", "ba/b")):
        p = subprocess.run(["yt-dlp", "-q", "--no-warnings", "-g", "-f", formato, url],
                           capture_output=True, text=True, timeout=120, env=red.entorno_minimo())
        lineas = [x for x in p.stdout.splitlines() if x.startswith("http")]
        if p.returncode or not lineas:
            raise FalloTwitch(f"yt-dlp no da la URL ({clave})")
        salida[clave] = lineas[0]
    return salida


def urls_hls(vod_id):
    """URLs HLS del VOD: {"video": …, "audio": …}. Primero la API de la web; si falla, yt-dlp."""
    if not re.fullmatch(r"[0-9]+", str(vod_id or "")):
        raise FalloTwitch("id de VOD no válido")
    errores = []
    for f in (_urls_gql, _urls_ytdlp):
        try:
            return f(str(vod_id))
        except (FalloTwitch, subprocess.SubprocessError, OSError) as e:
            errores.append(str(e))
    raise FalloTwitch("; ".join(errores))
