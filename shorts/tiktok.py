"""TikTok sin API y sin coste (fase 1).

Al programar un Short de Cacharrear con Juan, el bot manda al grupo de Telegram el vídeo (como mucho
48 MB: los bots de Telegram no pueden mandar más de 50) y el texto para TikTok, listo para copiar. Juan
lo programa en TikTok Studio a la misma hora (hasta 10 días antes) o lo sube a esa hora desde el móvil.

Por qué sin API: TikTok no aprueba apps de uso personal ni para copiar contenido de otras plataformas, y
sin su auditoría la API solo publica en privado. Así no hay tokens nuevos ni nada que mantener.

El texto no lleva el enlace de YouTube: en TikTok no se puede pulsar. Lleva una llamada a «enlace en mi
perfil» (el botón de YouTube del perfil). Si el Short habla de algo con lo que TikTok es estricto (PKG,
piratería, IPTV…), el mensaje lo avisa para que Juan decida.
"""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from datetime import timedelta

from . import estado as est
from . import ordenes, red

LLAMADA = "Vídeo completo paso a paso en YouTube (Cacharrear con Juan) — enlace en mi perfil 👆"
TOPE_MB = 48
MAX_PROGRAMAR = timedelta(days=10)          # TikTok Studio programa hasta 10 días antes

# Hashtags por tema (como mucho 3) + los dos fijos: 5 en total
TEMAS = [(r"\b(ps5|playstation)\b", "#ps5"),
         (r"\bwindows\b", "#windows"),
         (r"\b(fire ?tv|fire ?stick)\b", "#firetv"),
         (r"\b(android|apks?)\b", "#android"),
         (r"\b(dns|router|wifi|redes?)\b", "#redes"),
         (r"\b(proxmox|nas|servidor|homelab|tailscale|omv)\b", "#homelab"),
         (r"\b(pc|ordenador)\b", "#pc")]
FIJOS = ["#tecnologia", "#cacharrearconjuan"]

# Lo que en TikTok conviene no subir (retiradas automáticas) y lo que mejor como información
EVITAR = ("pkg", "fpkg", "piratear", "pirata", "pirateria", "crack", "crackear", "iptv", "juegos gratis",
          "warez", "torrent", "acestream", "backup de juegos", "copia de seguridad de juegos")
CUIDADO = ("exploit", "jailbreak", "hackear", "hack")


def _normal(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def _hay(palabras, texto):
    t = _normal(texto)
    return [p for p in palabras if re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", t)]


def hashtags(texto):
    t = _normal(texto)
    temas = [h for patron, h in TEMAS if re.search(patron, t)]
    return list(dict.fromkeys(temas[:3] + FIJOS))


def delicadas(texto):
    """(lo que conviene no subir a TikTok, lo que mejor como información) que aparece en el texto."""
    return _hay(EVITAR, texto), _hay(CUIDADO, texto)


def gancho_tiktok(idea):
    """El gancho para TikTok: el que el juez escribió para TikTok (más directo y sin palabras que TikTok castiga)
    si lo hay y no trae ninguna de esas; si no, el de YouTube. El título de YouTube no se toca."""
    propio = " ".join(str(idea.get("tiktok_gancho") or "").split())
    if propio and not any(delicadas(propio)):
        return propio
    return (idea.get("gancho") or "").strip()


def texto(idea, v=None):
    """El texto del vídeo en TikTok: título, gancho, llamada al vídeo completo y hashtags."""
    titulo = (idea.get("titulo") or "").strip()
    gancho = gancho_tiktok(idea)
    partes = [titulo]
    if gancho and _normal(gancho) not in _normal(titulo):
        partes.append(gancho[:300])
    partes.append(LLAMADA)
    partes.append(" ".join(hashtags(f"{titulo} {gancho} {(v or {}).get('titulo', '')}")))
    return "\n\n".join(partes)


def _duracion(ruta):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", ruta],
                       capture_output=True, text=True, timeout=60, env=red.entorno_minimo())
    try:
        return float(json.loads(p.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        return 0.0


def para_telegram(ruta, tope_mb=TOPE_MB):
    """El vídeo tal cual si cabe en Telegram; si no, recodificado (misma imagen) para que quepa."""
    tope = int(tope_mb * 1024 * 1024)
    if os.path.getsize(ruta) <= tope:
        return ruta
    dur = _duracion(ruta) or 120.0
    carpeta = tempfile.mkdtemp(prefix="tiktok_")
    salida = os.path.join(carpeta, os.path.basename(ruta))
    try:
        for factor in (0.92, 0.75):                 # margen: la tasa media no es exacta
            kbps = max(300, int(tope * factor * 8 / dur / 1000) - 128)
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", ruta, "-c:v", "libx264",
                            "-preset", "veryfast", "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", salida],
                           capture_output=True, timeout=1800, check=True, env=red.entorno_minimo())
            if os.path.getsize(salida) <= tope:
                return salida
        raise RuntimeError(f"el vídeo no baja de {tope_mb} MB")
    except BaseException:                           # (si no sale, la carpeta tiktok_* se borra entera)
        shutil.rmtree(carpeta, ignore_errors=True)
        raise


def cuando(idea, ahora=None):
    """La línea de cuándo subirlo a TikTok."""
    ahora = ahora or est.ahora()
    sale = est.fecha(idea.get("publicar_en"))
    if not sale or sale <= ahora:
        return "Ya está en YouTube: súbelo a TikTok cuando quieras."
    linea = f"Sale en YouTube el {ordenes.bonito(idea['publicar_en'])} (hora de España). Prográmalo en TikTok a esa hora."
    if sale - ahora > MAX_PROGRAMAR:
        desde = ordenes.bonito(est.iso(sale - MAX_PROGRAMAR)).rsplit(" a las ", 1)[0]
        linea += f" TikTok deja programar hasta 10 días antes: hazlo a partir del {desde}."
    return linea


def avisos(idea, v=None):
    evitar, cuidado = delicadas(f"{idea.get('titulo', '')} {gancho_tiktok(idea)}")
    if evitar:
        return (f"⛔ Habla de «{', '.join(evitar)}»: TikTok es estricto con eso y puede borrarlo o castigar la "
                "cuenta. Mejor no lo subas allí.")
    if cuidado:
        return f"⚠️ Habla de «{', '.join(cuidado)}»: en TikTok, mejor como información y sin enseñar descargas."
    padre = sorted(set().union(*delicadas((v or {}).get("titulo", ""))))
    if padre:                                       # el Short no lo nombra, pero sale de un vídeo que sí (Gemini)
        return (f"⚠️ El vídeo del que sale habla de «{', '.join(padre)}»: mira que el Short no lo enseñe antes "
                "de subirlo a TikTok.")
    return ""


def mandar(archivo, idea, v=None, tope_mb=TOPE_MB, ahora=None):
    """Manda al grupo el vídeo para TikTok y, aparte, su texto listo para copiar. True si llegó todo."""
    ruta = para_telegram(archivo, tope_mb)
    pie = "\n".join(x for x in (f"🎵 Para TikTok · {idea['n']}. {idea.get('titulo', '')}", cuando(idea, ahora),
                                avisos(idea, v)) if x)
    try:
        if not ordenes.mandar_video(ruta, pie, ligero=False):
            return False
        mensaje = "<pre>" + html.escape(texto(idea, v)) + "</pre>"
        comentario = " ".join(str(idea.get("tiktok_comentario") or "").split())
        copiar = None
        if comentario and not any(delicadas(comentario)):
            # Fijarlo como primer comentario al subirlo anima a comentar desde el principio (Gemini, 20-dic). Con <code> y un
            # botón: en los bloques <pre> cortos, el Telegram de Android no pone «Copiar código» (Juan, 1-ene)
            mensaje += "\n\n📌 Comentario para fijar:\n<code>" + html.escape(comentario) + "</code>"
            copiar = ("📋 Copiar el comentario", comentario)
        return ordenes.mandar(mensaje, html=True, copiar=copiar)
    finally:
        if ruta != archivo:                         # (la carpeta tiktok_* entera, no solo el vídeo)
            shutil.rmtree(os.path.dirname(ruta), ignore_errors=True)


def apuntar(idea, ok, maximo=3):
    """Deja anotado en la idea si el paquete llegó; si no, se reintenta en 30 min (como mucho 3 veces)."""
    if ok:
        idea.update(tiktok="mandado", tiktok_en=est.iso(est.ahora()))
        for k in ("tiktok_fallos", "tiktok_reintentar"):
            idea.pop(k, None)
        return
    idea["tiktok_fallos"] = int(idea.get("tiktok_fallos") or 0) + 1
    if idea["tiktok_fallos"] >= maximo:
        idea["tiktok"] = "fallo"
        idea.pop("tiktok_reintentar", None)
        ordenes.mandar(f"⚠️ No he podido mandarte para TikTok la {idea['n']} «{idea.get('titulo', '')}». "
                       f"Pídela otra vez con /tiktok {idea['n']} cuando quieras.")
    else:
        idea["tiktok"] = "pedido"
        idea["tiktok_reintentar"] = est.iso(est.ahora() + timedelta(minutes=30))
        if idea["tiktok_fallos"] == 1:              # (avisa ya en el primero, no en silencio hasta el tercero)
            ordenes.mandar(f"⚠️ No he podido mandarte para TikTok la {idea['n']} «{idea.get('titulo', '')}». "
                           f"Lo reintento en 30 min.")
