"""Estado entre ejecuciones (rama huérfana «estado», como en los radares).

estado.json guarda qué directos se han procesado y qué Shorts salieron. Es público: nada de
secretos ni URLs con tokens. El análisis de cada directo (con los subtítulos del juego) no va
ahí: en GitHub se guarda en la caché de Actions (SHORTS_CACHE), que no es pública, para no
repetirlo si falla la IA o la subida.
"""
import gzip
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

from . import discreto

TERMINADOS = {"hecho", "sin_momentos", "error", "omitido", "ideas", "pedido"}   # «pedido»: lo lleva el trabajo de /directo


def ahora():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fecha(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


AL_CARGAR, AL_GUARDAR = [], []     # (ia.py apunta aquí lo de los cupos diarios de Gemini)


def cargar(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            e = json.load(f)
    except (OSError, ValueError):
        e = None
    if not isinstance(e, dict):
        return {"version": 1, "vods": {}}
    e.setdefault("vods", {})
    discreto.abrir(e)
    for f_ in AL_CARGAR:                            # (un fallo aquí nunca deja el estado vacío)
        try:
            f_(e)
        except Exception as ex:  # noqa: BLE001
            print(f"[estado] {getattr(f_, '__name__', 'gancho')}: {type(ex).__name__}")
    return e


def guardar(e, ruta):
    for f_ in AL_GUARDAR:
        try:
            f_(e)
        except Exception as ex:  # noqa: BLE001
            print(f"[estado] {getattr(f_, '__name__', 'gancho')}: {type(ex).__name__}")
    e = discreto.sellar(e)                          # (lo de los vídeos ocultos, cifrado; falla antes que ir en claro)
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(ruta)), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, ruta)


def ruta_analisis(ruta_estado, vod_id):
    cache = os.environ.get("SHORTS_CACHE", "").strip()
    if cache:
        return os.path.join(os.path.abspath(cache), f"analisis-{vod_id}.json.gz")
    return os.path.join(os.path.dirname(os.path.abspath(ruta_estado)), "analisis", f"{vod_id}.json.gz")


def guardar_analisis(ruta_estado, vod_id, analisis):
    ruta = ruta_analisis(ruta_estado, vod_id)
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with gzip.open(ruta, "wt", encoding="utf-8") as f:
        json.dump(analisis, f, ensure_ascii=False)
    return ruta


def cargar_analisis(ruta_estado, vod_id):
    try:
        with gzip.open(ruta_analisis(ruta_estado, vod_id), "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, EOFError):
        return None


def _activa(v):
    """Con algo aún por hacer: una idea en cola, programada, con TikTok pedido o un /clip sin montar."""
    return any(i.get("estado") in ("en_cola", "programada") or i.get("tiktok") == "pedido"
               or (i.get("previa") == "pedida" and i.get("estado") == "propuesta")
               for i in v.get("ideas") or [])


def podar(e, ruta_estado, dias_analisis=3, dias_entrada=45, dias_principal=365):
    """Quita análisis de directos ya terminados hace días y entradas muy viejas. Nunca las que tienen algo
    pendiente, y las de vídeos del canal principal con ideas se guardan un año (sus números de idea y lo ya
    propuesto; antes caían a los 45 días: lo vio Gemini)."""
    limite_a, limite_e = ahora() - timedelta(days=dias_analisis), ahora() - timedelta(days=dias_entrada)
    for vid, v in list(e["vods"].items()):
        cuando = fecha(v.get("actualizado")) or fecha(v.get("creado"))
        if v.get("estado") in TERMINADOS and cuando and cuando < limite_a:
            try:
                os.remove(ruta_analisis(ruta_estado, vid))
            except OSError:
                pass
        limite = ahora() - timedelta(days=dias_principal) if str(vid).startswith(("yt:", "yt_h:")) and v.get("ideas") else limite_e
        if cuando and cuando < limite and not _activa(v):
            del e["vods"][vid]


def entrada(e, vod):
    v = e["vods"].setdefault(vod["id"], {"estado": "pendiente", "intentos": 0})
    for k in ("titulo", "juego", "creado", "segundos"):
        if vod.get(k) not in (None, ""):
            v[k] = vod[k]
    return v


def marcar(v, estado, **extra):
    v["estado"] = estado
    if estado not in ("esperando", "pedido", "procesando", "pendiente"):   # (acabó, bien o mal: largos._aplazar)
        for k in ("parcial", "reanudaciones"):
            v.pop(k, None)
    v["actualizado"] = iso(ahora())
    v.update(extra)
    return v


def reintento_en(v, minutos):
    v["siguiente"] = iso(ahora() + timedelta(minutes=minutos))


def toca(v):
    s = fecha(v.get("siguiente"))
    return s is None or s <= ahora()
