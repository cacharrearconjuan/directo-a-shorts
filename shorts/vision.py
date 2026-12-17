"""Mirar de verdad la imagen antes de poner título.

La IA que elige los momentos solo lee subtítulos y números: si un personaje dice «tú te peleas
con tigres», no sabe si sale un tigre. Aquí se sacan fotogramas del clip y:
- se lee el cartel de la pantalla roja («ELIMINADO» = te matan; «HAS FALLADO» = misión fallida);
- se le pide a un modelo con visión (Groq u OpenRouter gratis, nunca Google) que diga qué se ve.
Si no hay modelo con visión, no pasa nada: el título se hace solo con lo que hay, sin inventar.
"""
import base64
import os
import subprocess
import tempfile

import cv2
import numpy as np

from . import hls, ia, red

GROQ_MODELOS = "https://api.groq.com/openai/v1/models"
GROQ_CHAT = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_CHAT = "https://openrouter.ai/api/v1/chat/completions"
_modelos = {}


def fotograma(url_video, t, ancho=640):
    """Fotograma (BGR) del segundo `t` de la emisión, o None."""
    tmp = tempfile.mkdtemp(prefix="foto_")
    ruta_lista, ruta_jpg = os.path.join(tmp, "l.m3u8"), os.path.join(tmp, "f.jpg")
    try:
        base = hls.cargar(url_video).escribir(max(0.0, t - 1), t + 4, ruta_lista)
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *hls.ENTRADA,
                        "-i", ruta_lista, "-ss", f"{max(0.0, t - base):.2f}", "-frames:v", "1",
                        "-vf", f"scale={ancho}:-2", "-q:v", "3", ruta_jpg], capture_output=True, timeout=120)
        img = cv2.imread(ruta_jpg)
        return img
    except (hls.FalloHLS, OSError, subprocess.SubprocessError):
        return None
    finally:
        for r in (ruta_lista, ruta_jpg):
            try:
                os.remove(r)
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass


def cartel(img):
    """«ELIMINADO», «HAS FALLADO» o "" leyendo el centro de la pantalla roja."""
    if img is None:
        return ""
    from . import senales  # noqa: WPS433 (evita importar tesseract si no hace falta)
    h, w = img.shape[:2]
    c = img[int(h * 0.36):int(h * 0.62), int(w * 0.2):int(w * 0.8)]
    blanco = ((c[..., 0] > 190) & (c[..., 1] > 190) & (c[..., 2] > 190)).astype(np.uint8) * 255
    try:
        txt = senales._tesseract(255 - blanco, psm=7, tsv=False).lower()
    except Exception:  # sin tesseract o se colgó
        return ""
    txt = "".join(ch for ch in txt if ch.isalpha())
    if "elimin" in txt or "minado" in txt:
        return "ELIMINADO"
    if "falla" in txt or "fallad" in txt:
        return "HAS FALLADO"
    return ""


def _jpg(img):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode() if ok else None


def _modelos_groq(clave):
    if "groq" not in _modelos:
        r = red.pedir(GROQ_MODELOS, cabeceras={"Authorization": "Bearer " + clave}, timeout=30)
        ids = []
        try:
            ids = [str(m.get("id")) for m in r.json().get("data") or []] if r.ok else []
        except (ValueError, AttributeError):
            pass
        # Los de Meta Llama 4 ven imágenes; cualquiera con «vision» en el nombre, también.
        valen = [m for m in ids if any(x in m for x in ("llama-4", "vision", "-vl", "vl-", "scout", "maverick"))
                 and "guard" not in m]
        print(f"[vision] Groq tiene {len(ids)} modelos; con imagen: {', '.join(valen) or 'ninguno'}")
        _modelos["groq"] = sorted(valen, key=lambda m: ("scout" not in m, m))
    return _modelos["groq"]


def _modelos_openrouter(excluir):
    if "openrouter" not in _modelos:
        r = red.pedir(ia.MODELOS_OPENROUTER, timeout=30)
        ids = []
        try:
            for m in r.json().get("data") or []:
                mid = str(m.get("id") or "")
                entrada = ((m.get("architecture") or {}).get("input_modalities")) or []
                if mid.endswith(":free") and "image" in entrada and ia._autor(mid) not in excluir | {"openrouter"}:
                    ids.append(mid)
        except (ValueError, AttributeError):
            pass
        _modelos["openrouter"] = ids[:3]
        print(f"[vision] OpenRouter gratis con imagen: {', '.join(ids[:3]) or 'ninguno'}")
    return _modelos["openrouter"]


PREGUNTA = ("Son fotogramas de una partida de un videojuego, en orden. Di en castellano de España, en una o "
            "dos frases cortas, qué se ve: quién o qué aparece (personas, animales, vehículos) y qué está "
            "pasando. Solo lo que se ve con claridad; si no se distingue algo, no lo nombres. Responde en "
            "JSON: {\"descripcion\": \"...\"}")


def describir(imagenes, conf, registro=print):
    """Descripción corta de lo que se ve en `imagenes` (BGR), o "" si no hay modelo con visión."""
    urls = [u for u in (_jpg(i) for i in imagenes if i is not None) if u][:5]
    if not urls:
        return ""
    contenido = [{"type": "text", "text": PREGUNTA}] + [{"type": "image_url", "image_url": {"url": u}} for u in urls]
    excluir = {x.lower() for x in (conf.get("vision") or {}).get("excluir_autores", ["google"])}
    intentos = []
    groq = os.environ.get("GROQ_API_KEY", "").strip()
    if groq:
        intentos += [(GROQ_CHAT, groq, m, None) for m in _modelos_groq(groq)[:2]]
    orouter = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if orouter:
        ids = _modelos_openrouter(excluir)
        if ids:
            intentos.append((OPENROUTER_CHAT, orouter, ids[0], ids))
    if not intentos:
        registro("[vision] no hay ningún modelo con visión disponible; el título se hace sin mirar la imagen")
    for url, clave, modelo, lista in intentos:
        datos = {"model": modelo, "temperature": 0.2, "max_tokens": 300,
                 "messages": [{"role": "user", "content": contenido}]}
        if lista:
            datos["models"] = lista
        r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + clave}, timeout=90, metodo="POST")
        try:
            j = r.json() if r.ok else None
            if j and ia._autor(j.get("model")) in excluir:
                raise ValueError("modelo excluido")
            out = ia.extraer_json(j["choices"][0]["message"]["content"]) if j else None
        except (ValueError, KeyError, IndexError, TypeError):
            out = None
        d = " ".join(str((out or {}).get("descripcion") or "").split())[:300]
        if d:
            registro(f"[vision] {modelo}: {d}")
            return d
        registro(f"[vision] {modelo} no sirvió (HTTP {r.status})")
    return ""
