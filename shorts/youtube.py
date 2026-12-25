"""YouTube: buscar el directo en el canal (RSS público) y subir los Shorts (API oficial).

La subida usa OAuth con un token de refresco guardado en los secretos de GitHub
(YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN). Antes de subir nada se
comprueba que el token es del canal configurado: si no, no se sube.
"""
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from . import red

RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
SUBIDA = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}


class FalloYouTube(Exception):
    pass


def sin_cuota(error):
    """¿Falló porque se agotó la cuota diaria de la API (o el tope de subidas del día)?"""
    return bool(re.search(r"quotaExceeded|dailyLimitExceeded|uploadLimitExceeded", str(error)))


def vuelta_cuota(ahora=None):
    """Las 9:05 siguientes en España: la cuota diaria se renueva a medianoche de California (las 9:00, o las 8:00 las
    pocas semanas al año en que no coinciden los cambios de hora)."""
    try:
        from zoneinfo import ZoneInfo
        zona = ZoneInfo("Europe/Madrid")
    except Exception:  # noqa: BLE001 (sin base de datos de husos: la hora de invierno, que nunca llega antes)
        zona = timezone(timedelta(hours=1))
    aqui = (ahora or datetime.now(timezone.utc)).astimezone(zona)
    las = aqui.replace(hour=9, minute=5, second=0, microsecond=0)
    if las <= aqui:
        las += timedelta(days=1)                    # (hora de reloj: también el día del cambio de hora)
    return las.astimezone(timezone.utc)


def _normal(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9#]+", " ", t).strip()


def leer_rss(texto):
    """[{id, titulo, publicado}] de la RSS del canal."""
    try:
        raiz = ET.fromstring(texto)
    except ET.ParseError:
        return []
    out = []
    for e in raiz.findall("a:entry", NS):
        vid = (e.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            out.append({"id": vid, "titulo": (e.findtext("a:title", default="", namespaces=NS) or "").strip(),
                        "publicado": (e.findtext("a:published", default="", namespaces=NS) or "").strip()})
    return out


def videos_del_canal(canal_id):
    r = red.pedir(RSS.format(canal_id), timeout=20)
    return leer_rss(r.texto) if r.ok else []


def buscar_directo(titulo, creado, videos):
    """El vídeo de YouTube del mismo directo: mismo título (sin fijarse en mayúsculas,
    tildes ni emojis). Si hay varios, el publicado más cerca de la hora del VOD de Twitch."""
    objetivo = _normal(titulo)
    if not objetivo:
        return None
    iguales = [v for v in videos if _normal(v["titulo"]) == objetivo]
    if not iguales:
        return None
    try:
        t0 = datetime.fromisoformat(str(creado).replace("Z", "+00:00"))
    except ValueError:
        return iguales[0]["id"]

    def distancia(v):
        try:
            return abs((datetime.fromisoformat(v["publicado"].replace("Z", "+00:00")) - t0).total_seconds())
        except ValueError:
            return float("inf")
    return min(iguales, key=distancia)["id"]


def alinear_directo(acceso, titulo, creado, videos):
    """(id del vídeo de YouTube del mismo directo, desfase en s) para enlazar el segundo exacto.
    t_youtube = t_twitch + desfase. Se usa la hora real de inicio de la emisión en YouTube
    (liveStreamingDetails.actualStartTime) frente a la del VOD de Twitch; si el directo se partió en
    varios vídeos con el mismo título, se elige el que contiene el momento. Gasta 1 unidad de cuota."""
    objetivo = _normal(titulo)
    ids = [v["id"] for v in videos if objetivo and _normal(v["titulo"]) == objetivo]
    t0 = _fecha_iso(creado)
    if not ids:
        return []
    if not t0:
        return [(ids[0], None, 0)]
    r = red.pedir(f"{API}/videos?part=liveStreamingDetails,contentDetails&id={','.join(ids[:20])}",
                  cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
    if not r.ok:
        return [(ids[0], None, 0)]
    tramos = []
    for it in r.json().get("items") or []:
        ini = _fecha_iso(((it.get("liveStreamingDetails") or {}).get("actualStartTime")))
        m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", (it.get("contentDetails") or {}).get("duration") or "")
        dur = (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)) if m else 0
        if ini:
            tramos.append((it["id"], ini, dur))
    if not tramos:
        return [(ids[0], None, 0)]
    tramos.sort(key=lambda x: x[1])
    return [(vid, (t0 - ini).total_seconds(), dur) for vid, ini, dur in tramos]


def _fecha_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")) if s else None
    except ValueError:
        return None


def enlace_en_directo(tramos, t):
    """De los tramos de alinear_directo, el (id, segundo) que contiene el momento t de Twitch."""
    if not tramos:
        return None, None
    for vid, desfase, dur in tramos:
        if desfase is None:
            continue
        ty = t + desfase
        if 0 <= ty <= (dur or 10 ** 9):
            return vid, int(ty)
    return tramos[0][0], None


# --- Directos ya emitidos (Twitch los borra a los 7 días; YouTube los guarda) --------------

DIRECTO_YT = "ytd-"         # clave en el estado de un directo que solo se saca de YouTube: «ytd-<id>»


def id_directo(clave):
    """Id de YouTube de una clave «ytd-…» (directo que solo está en YouTube); None si es de Twitch u otra."""
    c = str(clave or "")
    return c[len(DIRECTO_YT):] if c.startswith(DIRECTO_YT) and len(c) > len(DIRECTO_YT) else None


def _segundos(dur):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur or "")
    return (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)) if m else 0


def _ficha(v):
    """{id, titulo, creado (inicio real de la emisión), publicado, segundos, privacidad, canal, edad, emitido}.
    `edad`: tiene restricción de edad; sin iniciar sesión (cookies, que no van en la nube) YouTube no deja
    bajarlo («Sign in to confirm your age»)."""
    sn, ld, st, cd = (v.get(k) or {} for k in ("snippet", "liveStreamingDetails", "status", "contentDetails"))
    segundos = _segundos(cd.get("duration"))
    return {"id": v["id"], "titulo": sn.get("title", ""), "segundos": segundos,
            "creado": ld.get("actualStartTime") or sn.get("publishedAt") or "",
            "publicado": sn.get("publishedAt") or "", "privacidad": st.get("privacyStatus"),
            "canal": sn.get("channelId", ""),
            "edad": (cd.get("contentRating") or {}).get("ytRating") == "ytAgeRestricted",
            # un directo de verdad (no un estreno), ya terminado y público: se puede bajar por el proxy
            # (sin cookies) y no pasa nada porque su id salga en los registros públicos de GitHub
            "emitido": es_directo(v, segundos) and bool(ld.get("actualEndTime"))
                       and st.get("privacyStatus") == "public"}


def es_id(video_id):
    """¿Un id de vídeo de YouTube (11 caracteres de [A-Za-z0-9_-])?"""
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", str(video_id or "")))


def _es_de_google(url):
    import urllib.parse
    try:
        p = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    return p.scheme == "https" and (host == "www.googleapis.com" or host.endswith(".googleapis.com"))


def directo_por_id(acceso, video_id):
    """Ficha de un vídeo (1 unidad de cuota), o None si no existe o no se ve."""
    if not es_id(video_id):
        return None
    r = red.pedir(f"{API}/videos?part=snippet,status,contentDetails,liveStreamingDetails&id={video_id}",
                  cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo leer el vídeo ({_motivo(r)})")
    items = r.json().get("items") or []
    return _ficha(items[0]) if items else None


def directos_del_canal(acceso, paginas=4):
    """Directos ya emitidos del canal del token, del más nuevo al más viejo. Solo los públicos (ver
    `_ficha`). Gasta 1 unidad de cuota más 2 por cada 50 subidas."""
    cab = {"Authorization": "Bearer " + acceso}
    r = red.pedir(f"{API}/channels?part=contentDetails&mine=true", cabeceras=cab, timeout=30)
    items = (r.json().get("items") or []) if r.ok else []
    if not items:
        raise FalloYouTube(f"no se pudo leer el canal ({_motivo(r) if not r.ok else 'el token no tiene canal'})")
    lista = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    out, pagina = [], ""
    for _ in range(paginas):
        r = red.pedir(f"{API}/playlistItems?part=contentDetails&maxResults=50&playlistId={lista}"
                      + (f"&pageToken={pagina}" if pagina else ""), cabeceras=cab, timeout=30)
        if not r.ok:
            raise FalloYouTube(f"no se pudieron leer las subidas ({_motivo(r)})")
        j = r.json()
        ids = [i for i in ((it.get("contentDetails") or {}).get("videoId") for it in j.get("items") or []) if i]
        if ids:
            rv = red.pedir(f"{API}/videos?part=snippet,status,contentDetails,liveStreamingDetails&id={','.join(ids)}",
                           cabeceras=cab, timeout=30)
            if not rv.ok:
                raise FalloYouTube(f"no se pudieron leer los vídeos ({_motivo(rv)})")
            out += [f for f in (_ficha(v) for v in rv.json().get("items") or []) if f["emitido"]]
        pagina = j.get("nextPageToken")
        if not pagina:
            break
    return sorted(out, key=lambda f: f["creado"], reverse=True)


# --- Subida -----------------------------------------------------------------

def credenciales():
    c = {k: os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")}
    return c if all(c.values()) else None


def comprobar_cliente():
    """Con YT_CLIENT_ID y YT_CLIENT_SECRET (sin token todavía), pregunta a Google si el cliente existe
    y el secreto casa: se le manda un código inventado; «invalid_grant» = cliente y secreto bien."""
    cid, sec = (os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET"))
    if not cid or not sec:
        raise FalloYouTube("faltan YT_CLIENT_ID o YT_CLIENT_SECRET")
    if not cid.endswith(".apps.googleusercontent.com"):
        raise FalloYouTube(f"YT_CLIENT_ID no parece un ID de cliente (tiene {len(cid)} caracteres y no acaba en "
                           "«.apps.googleusercontent.com»)")
    r = red.pedir(TOKEN, form={"client_id": cid, "client_secret": sec, "code": "comprobacion",
                               "grant_type": "authorization_code", "redirect_uri": "http://127.0.0.1"}, timeout=30)
    try:
        err = (r.json() or {}).get("error", "")
    except ValueError:
        err = ""
    if err == "invalid_grant":
        return "ID de cliente y secreto correctos"
    if err == "invalid_client":
        raise FalloYouTube("Google no reconoce el cliente: el ID no existe o el secreto no es de ese cliente")
    raise FalloYouTube(f"respuesta inesperada de Google ({r.status} {err})")


CADUCA_EN = None   # segundos que le quedan al token de refresco, si Google lo dice (proyecto en «Prueba»)


def token_acceso(cred=None):
    global CADUCA_EN
    cred = cred or credenciales()
    if not cred:
        raise FalloYouTube("faltan los secretos YT_CLIENT_ID, YT_CLIENT_SECRET o YT_REFRESH_TOKEN")
    r = red.pedir(TOKEN, form={"client_id": cred["YT_CLIENT_ID"], "client_secret": cred["YT_CLIENT_SECRET"],
                               "refresh_token": cred["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"},
                  metodo="POST", timeout=30)
    try:
        j = r.json()
    except ValueError:
        j = {}
    if not r.ok or not j.get("access_token"):
        motivo = j.get("error") or r.error or r.status
        if motivo == "invalid_grant":
            raise FalloYouTube("Google rechaza el token de refresco (invalid_grant): caducado o revocado. "
                               "Si el proyecto de Google Cloud está en modo «Prueba», caduca a los 7 días: "
                               "ponlo «En producción» y vuelve a sacar el token")
        raise FalloYouTube(f"no se pudo renovar el acceso ({motivo})")
    CADUCA_EN = j.get("refresh_token_expires_in")
    global PERMISOS
    PERMISOS = j.get("scope") or ""                 # p. ej. «…/youtube.upload …/youtube.readonly»
    return j["access_token"]


PERMISOS = ""


def nombres_permisos(permisos):
    """«readonly, upload»: los permisos de una clave, para el registro (no son secretos)."""
    return ", ".join(sorted(x.rsplit("/", 1)[-1].replace("youtube.", "") for x in (permisos or "").split())) or "?"


def canal_del_token(acceso):
    """(id, nombre) del canal al que sube este token. Necesita el permiso youtube.readonly."""
    r = red.pedir(f"{API}/channels?part=id,snippet&mine=true",
                  cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo comprobar el canal ({_motivo(r)})")
    items = (r.json() or {}).get("items") or []
    if not items:
        raise FalloYouTube("el token no tiene canal de YouTube")
    return items[0]["id"], (items[0].get("snippet") or {}).get("title", "")


def comprobar_canal(acceso, canal_id):
    cid, nombre = canal_del_token(acceso)
    if cid != canal_id:
        raise FalloYouTube(f"el token es del canal «{nombre}» ({cid}), no del configurado ({canal_id}): no subo nada")
    return nombre


def _sin_angulos(t):
    """YouTube rechaza «<» y «>» en el título, la descripción y las etiquetas (p. ej. un «<3»)."""
    return re.sub(r"[<>]", "", str(t or ""))


def metadatos(titulo, descripcion, etiquetas, privacidad="public", publicar_en=None):
    status = {"privacyStatus": privacidad, "selfDeclaredMadeForKids": False,
              "containsSyntheticMedia": False}
    if publicar_en:
        status = dict(status, privacyStatus="private", publishAt=publicar_en)
    etiquetas = [" ".join(_sin_angulos(t).split()) for t in etiquetas]
    return {"snippet": {"title": " ".join(_sin_angulos(titulo).split())[:100],
                        "description": _sin_angulos(descripcion)[:4900],
                        "tags": [t for t in etiquetas if t][:15], "categoryId": "20",
                        "defaultLanguage": "es"},
            "status": status}


def subida_previa(acceso, titulo, desde):
    """Id de un vídeo con ese título que el canal subió después de `desde` (ISO), privado o no: un
    intento anterior que YouTube sí recibió aunque el trabajo se cortara (así no se sube dos veces un
    Short programado, que es privado hasta su hora). None si no hay. 2 unidades de cuota."""
    cab = {"Authorization": "Bearer " + acceso}
    r = red.pedir(f"{API}/channels?part=contentDetails&mine=true", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo leer el canal ({_motivo(r)})")
    lista = r.json()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    r = red.pedir(f"{API}/playlistItems?part=snippet&maxResults=25&playlistId={lista}", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudieron leer las subidas ({_motivo(r)})")
    try:
        desde_dt = datetime.fromisoformat(str(desde).replace("Z", "+00:00"))
    except ValueError:
        return None
    for it in (r.json() or {}).get("items") or []:
        sn = it.get("snippet") or {}
        try:
            cuando = datetime.fromisoformat(str(sn.get("publishedAt")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if cuando >= desde_dt and " ".join(str(sn.get("title") or "").split()) == " ".join(str(titulo).split()):
            return (sn.get("resourceId") or {}).get("videoId")
    return None


def subidas_recientes(acceso, dias=3, solo_publicos=False):
    """{título: id} de los vídeos que el canal subió en los últimos `dias` días (incluidos los
    privados y programados). Sirve para no subir dos veces el mismo Short si una ejecución se
    cortó después de subirlo. Gasta 2 unidades de cuota."""
    cab = {"Authorization": "Bearer " + acceso}
    r = red.pedir(f"{API}/channels?part=contentDetails&mine=true", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo leer el canal ({_motivo(r)})")
    try:
        lista = r.json()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise FalloYouTube("el canal no tiene lista de subidas")
    r = red.pedir(f"{API}/playlistItems?part=snippet,status&maxResults=50&playlistId={lista}", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudieron leer las subidas ({_motivo(r)})")
    limite = datetime.now(timezone.utc) - timedelta(days=dias)
    out = {}
    for it in (r.json() or {}).get("items") or []:
        sn = it.get("snippet") or {}
        try:
            cuando = datetime.fromisoformat(str(sn.get("publishedAt")).replace("Z", "+00:00"))
        except ValueError:
            continue
        vid = (sn.get("resourceId") or {}).get("videoId")
        if solo_publicos and (it.get("status") or {}).get("privacyStatus") == "private":
            continue                                # se publica aparte una copia de uno privado
        if vid and cuando >= limite and sn.get("title"):
            out[" ".join(sn["title"].split())] = vid
    return out


def subir(acceso, ruta, meta, timeout=600):
    """Subida reanudable en una sola petición PUT. Devuelve el id del vídeo."""
    tam = os.path.getsize(ruta)
    r = red.pedir(SUBIDA, cabeceras={"Authorization": "Bearer " + acceso, "X-Upload-Content-Type": "video/mp4",
                                     "X-Upload-Content-Length": str(tam)},
                  datos=meta, metodo="POST", timeout=60)
    destino = r.cabecera("Location")
    # (el token solo viaja a Google: https y un servidor *.googleapis.com)
    if not r.ok or not _es_de_google(destino):
        raise FalloYouTube(f"no se pudo empezar la subida ({_motivo(r)})")
    with open(ruta, "rb") as f:
        datos = f.read()
    r = red.pedir(destino, cabeceras={"Authorization": "Bearer " + acceso, "Content-Type": "video/mp4"},
                  datos=datos, metodo="PUT", timeout=timeout)
    if not r.ok:
        raise FalloYouTube(f"la subida falló ({_motivo(r)})")
    try:
        vid = r.json().get("id")
    except ValueError:
        vid = None
    if not vid:
        raise FalloYouTube("YouTube no devolvió el id del vídeo")
    return vid


def _motivo(r):
    try:
        err = (r.json() or {}).get("error") or {}
        razones = ",".join(e.get("reason", "") for e in err.get("errors") or [] if e.get("reason"))
        return f"HTTP {r.status} {razones}".strip()
    except (ValueError, AttributeError):
        return r.error or f"HTTP {r.status}"



ESTRENO_MAX = 45 * 60


def es_directo(video, segundos):
    """¿Es la grabación de un directo? Ojo: los ESTRENOS (Juan estrena así casi todos sus vídeos) también
    traen liveStreamingDetails; se distinguen por la duración (sus vídeos duran minutos, los directos horas)."""
    return bool(video.get("liveStreamingDetails")) and segundos >= ESTRENO_MAX


def listar_subidas(acceso, n=20):
    """Últimas subidas del canal: [{id, titulo, privacidad, publicar_en, duracion, segundos, bloqueo}].
    `bloqueo`: texto si YouTube lo ha rechazado o restringido por países (Content ID…), si no "".
    Gasta 3 unidades de cuota."""
    cab = {"Authorization": "Bearer " + acceso}
    r = red.pedir(f"{API}/channels?part=contentDetails&mine=true", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudo leer el canal ({_motivo(r)})")
    lista = r.json()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    r = red.pedir(f"{API}/playlistItems?part=snippet&maxResults={n}&playlistId={lista}", cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudieron leer las subidas ({_motivo(r)})")
    ids = [((it.get("snippet") or {}).get("resourceId") or {}).get("videoId") for it in r.json().get("items") or []]
    ids = [i for i in ids if i]
    if not ids:
        return []
    r = red.pedir(f"{API}/videos?part=snippet,status,contentDetails,liveStreamingDetails&id={','.join(ids)}",
                  cabeceras=cab, timeout=30)
    if not r.ok:
        raise FalloYouTube(f"no se pudieron leer los vídeos ({_motivo(r)})")
    out = []
    for v in r.json().get("items") or []:
        st, cd = v.get("status") or {}, v.get("contentDetails") or {}
        dur = cd.get("duration") or ""
        m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur)
        segundos = (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)) if m else 0
        bloqueo = ""
        if st.get("uploadStatus") in ("rejected", "failed"):
            bloqueo = f"rechazado ({st.get('rejectionReason') or st.get('failureReason') or 'sin motivo'})"
        # Un bloqueo en uno o dos países (p. ej. Alemania) es normal con música del juego: solo cuenta si
        # afecta a España o a muchos países.
        rr = cd.get("regionRestriction") or {}
        bloq, perm = rr.get("blocked") or [], rr.get("allowed")
        if "ES" in bloq or len(bloq) >= 10:
            bloqueo = bloqueo or f"bloqueado en {len(bloq)} países" + (" (también en España)" if "ES" in bloq else "")
        elif perm is not None and "ES" not in perm:
            bloqueo = bloqueo or f"no se ve en España (solo en {len(perm)} países)"
        emision = (v.get("snippet") or {}).get("liveBroadcastContent", "none")
        ld = v.get("liveStreamingDetails") or {}
        # Un ESTRENO (o un directo) programado no trae publishAt: sale a su scheduledStartTime
        publicar_en = st.get("publishAt") or (ld.get("scheduledStartTime") if emision == "upcoming" else None)
        out.append({"id": v["id"], "titulo": (v.get("snippet") or {}).get("title", ""),
                    "privacidad": st.get("privacyStatus"), "publicar_en": publicar_en,
                    "estreno": emision == "upcoming",
                    "duracion": dur, "segundos": segundos, "bloqueo": bloqueo,
                    "estado_subida": st.get("uploadStatus"), "rechazo": st.get("rejectionReason"), "region": bool(rr),
                    "directo": es_directo(v, segundos),
                    "emision": (v.get("snippet") or {}).get("liveBroadcastContent", "none"),
                    "publicado": (v.get("snippet") or {}).get("publishedAt")})
    return out


def estadisticas(acceso, ids):
    """[{id, titulo, visitas, publico, publicado}] de esos vídeos (1 unidad de cuota por cada 50). Solo lectura
    (youtube.readonly): para que el juez aprenda qué Shorts funcionan de verdad."""
    out = []
    ids = [i for i in ids if es_id(i)]               # (nada raro en la dirección)
    for k in range(0, len(ids), 50):
        r = red.pedir(f"{API}/videos?part=snippet,status,statistics&id={','.join(ids[k:k + 50])}",
                      cabeceras={"Authorization": "Bearer " + acceso}, timeout=30)
        if not r.ok:
            raise FalloYouTube(f"no se pudieron leer las visitas ({_motivo(r)})")
        for v in r.json().get("items") or []:
            st = v.get("status") or {}
            out.append({"id": v["id"], "titulo": (v.get("snippet") or {}).get("title", ""),
                        "visitas": int((v.get("statistics") or {}).get("viewCount") or 0),
                        "publico": st.get("privacyStatus") == "public",
                        "publicado": st.get("publishAt") or (v.get("snippet") or {}).get("publishedAt")})
    return out
