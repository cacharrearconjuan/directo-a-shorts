"""Mirar de verdad la imagen antes de poner título.

La IA que elige los momentos solo lee subtítulos y números: si un personaje dice «tú te peleas
con tigres», no sabe si sale un tigre. Aquí se sacan fotogramas del clip y:
- se lee el cartel de la pantalla roja («ELIMINADO» = te matan; «HAS FALLADO» = misión fallida);
- se le pide a un modelo con visión que diga qué se ve y si hay acción. Primero super-ia (FreeLLMAPI
  manda las peticiones con imagen solo a sus modelos con visión: Llama 4 de NVIDIA, GLM-4.6V Flash de
  Z.ai, Nemotron VL de OpenRouter…), y si no (LXC apagada), GLM-4.6V Flash de Z.ai con su clave
  (ZAI_API_KEY), Groq u OpenRouter directos. Nunca Google.
Si no hay modelo con visión, no pasa nada: el título se hace solo con lo que hay, sin inventar.
"""
import base64
import re
import os
import subprocess
import tempfile
import time

import cv2
import numpy as np

from . import hls, ia, idioma, red

GROQ_MODELOS = "https://api.groq.com/openai/v1/models"
GROQ_CHAT = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_CHAT = "https://openrouter.ai/api/v1/chat/completions"
ZAI_CHAT = "https://api.z.ai/api/paas/v4/chat/completions"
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


def mosaico(imagenes, ancho=None):
    """Hasta 9 fotogramas en una sola imagen (2×2 hasta 4, 3×3 hasta 9; en orden de lectura).
    Una sola imagen porque varias imágenes por petición dan HTTP 400 en algunos modelos."""
    fotos = [i for i in imagenes if i is not None][:9]
    if not fotos:
        return None
    if len(fotos) == 1:
        return cv2.resize(fotos[0], (ancho or 480, (ancho or 480) * 9 // 16), interpolation=cv2.INTER_AREA)
    cols = 2 if len(fotos) <= 4 else 3
    ancho = ancho or (480 if cols == 2 else 400)
    fotos = [cv2.resize(i, (ancho, ancho * 9 // 16), interpolation=cv2.INTER_AREA) for i in fotos]
    for k, f in enumerate(fotos, 1):                # número en cada celda: el orden no se confunde
        cv2.rectangle(f, (0, 0), (34, 30), (0, 0, 0), -1)
        cv2.putText(f, str(k), (8, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2, cv2.LINE_AA)
    while len(fotos) % cols:
        fotos.append(np.zeros_like(fotos[0]))
    filas = [np.hstack(fotos[k:k + cols]) for k in range(0, len(fotos), cols)]
    return np.vstack(filas)


PREGUNTA = ("Es una imagen con uno o varios fotogramas de un clip de una partida de un videojuego (si son "
            "varios, van numerados en la esquina en el orden en que pasan: izquierda a derecha y de arriba abajo). Responde en castellano de "
            "España. «descripcion»: una o dos frases cortas con lo que se ve: quién o qué aparece (personas, "
            "animales, vehículos) y qué está pasando; solo lo que se distingue con claridad, sin suponer. "
            "«accion»: de 0 a 10, cuánta acción hay (0 = caminar, hablar o un menú; 3 = solo conducir, aunque "
            "sea deprisa o de noche, sin que pase nada más; 5 = esconderse o huir a pie; 8 o más = choque, "
            "vuelco, atropello, robo o bajarse del coche a pelear; 10 = tiroteo, ataque o persecución con golpes). Responde solo JSON: "
            "{\"descripcion\": \"...\", \"accion\": 0}")


def _intentos(conf):
    """(nombre, url, clave, modelo, lista_de_modelos) en orden: super-ia, Groq, OpenRouter."""
    excluir = {x.lower() for x in (conf.get("vision") or {}).get("excluir_autores", ["google"])}
    out = []
    for p in conf["ia"]["proveedores"]:
        if p.get("pasarela") and p.get("vision") and ia._url(p) and ia._clave(p) and p in ia.proveedores(conf):
            out.append((p["nombre"], ia._url(p), ia._clave(p), p["vision"], None))
    zai = os.environ.get("ZAI_API_KEY", "").strip()
    if zai:                                         # GLM-4.6V Flash: gratis y ve imágenes (sin la LXC)
        for m in (conf.get("vision") or {}).get("modelos_zai", ["glm-4.6v-flash", "glm-4.1v-thinking-flash", "glm-4v-flash"]):
            out.append(("zai", ZAI_CHAT, zai, m, None))
    groq = os.environ.get("GROQ_API_KEY", "").strip()
    if groq:
        out += [("groq", GROQ_CHAT, groq, m, None) for m in _modelos_groq(groq)[:2]]
    orouter = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if orouter:
        ids = _modelos_openrouter(excluir)
        if ids:
            out.append(("openrouter", OPENROUTER_CHAT, orouter, ids[0], ids))
    return out, excluir


def fotogramas_tramo(url_video, t, duracion=60, n=9, ancho=640):
    """n fotogramas repartidos en [t, t+duracion), con una sola lectura del vídeo."""
    tmp = tempfile.mkdtemp(prefix="tramo_")
    try:
        lista = os.path.join(tmp, "l.m3u8")
        base = hls.cargar(url_video).escribir(max(0.0, t), t + duracion + 2, lista)
        paso = duracion / n
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *hls.ENTRADA,
                        "-i", lista, "-ss", f"{max(0.0, t - base) + paso / 2:.2f}", "-t", f"{duracion:.1f}",
                        "-vf", f"fps=1/{paso:g},scale={ancho}:-2", "-q:v", "3", os.path.join(tmp, "f%02d.jpg")],
                       capture_output=True, timeout=180)
        fotos = sorted(x for x in os.listdir(tmp) if x.endswith(".jpg"))
        return [cv2.imread(os.path.join(tmp, x)) for x in fotos][:n]
    except (hls.FalloHLS, OSError, subprocess.SubprocessError):
        return []
    finally:
        import shutil  # noqa: WPS433
        shutil.rmtree(tmp, ignore_errors=True)


def fotogramas_video(ruta, n=9):
    """n fotogramas repartidos de la zona del juego de un Short ya montado (1080×608 en el centro)."""
    from . import montaje
    tmp = tempfile.mkdtemp(prefix="short_")
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", ruta],
                           capture_output=True, text=True, timeout=60)
        dur = float(p.stdout.strip() or 0)
        fotos = []
        for k in range(n):
            t = dur * (k + 0.5) / n
            salida = os.path.join(tmp, f"{k}.jpg")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{t:.2f}", "-i", ruta,
                            "-frames:v", "1", "-vf",
                            f"crop={montaje.ANCHO}:{montaje.ALTO_JUEGO}:0:{montaje.Y_JUEGO},scale=640:-2", salida],
                           capture_output=True, timeout=60)
            fotos.append(cv2.imread(salida))
        return [f for f in fotos if f is not None]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    finally:
        import shutil  # noqa: WPS433
        shutil.rmtree(tmp, ignore_errors=True)


COMPROBAR = ("Es una imagen con 4 fotogramas en orden (izquierda a derecha, arriba abajo) de un Short de un "
             "videojuego. Di en castellano de España, en dos frases, qué se ve en concreto: lugar, personajes, "
             "animales o vehículos y qué hacen. Solo lo que se ve con claridad. Responde solo JSON: "
             "{\"descripcion\": \"...\", \"accion\": 0}")


EXPLORAR = ("Es una imagen con 4 fotogramas seguidos (izquierda a derecha, arriba abajo) de un minuto de una "
            "partida de GTA 6. Responde en castellano de España. «descripcion»: qué pasa en concreto, en una o "
            "dos frases: dónde están, quién o qué aparece y qué hace. Fíjate sobre todo en lo que haría único "
            "este minuto: animales, vehículos raros (avión, helicóptero, barco, moto de agua…), lugares "
            "llamativos, accidentes absurdos, algo gracioso o fuera de lo normal. Solo lo que se ve con claridad. "
            "«accion»: 0-10. «especial»: 0-10, cuánto se distingue este minuto del resto de una partida normal "
            "(0 = conducir o andar como siempre). Responde solo JSON: "
            "{\"descripcion\": \"...\", \"accion\": 0, \"especial\": 0}")


def mirar(imagenes, conf, registro=print, caidos=None, pregunta=None, preferir=None):
    """{"descripcion": str, "accion": 0-10 o None, "modelo": str} de lo que se ve, o None si no hay
    ningún modelo con visión que responda. `caidos` (set) recuerda los que fallaron en esta ejecución."""
    img = mosaico(imagenes)
    if img is None:
        return None
    # Una sola imagen: hay modelos con visión que solo admiten una por petición.
    contenido = [{"type": "text", "text": pregunta or PREGUNTA},
                 {"type": "image_url", "image_url": {"url": _jpg(img)}}]
    intentos, excluir = _intentos(conf)
    if preferir:
        intentos.sort(key=lambda x: x[0] != preferir)
    caidos = caidos if caidos is not None else set()
    intentos = [x for x in intentos if x[0] + "/" + x[3] not in caidos]
    if not intentos:
        registro("[vision] no hay ningún modelo con visión disponible; el título se hace sin mirar la imagen")
    for nombre, url, clave, modelo, lista in intentos:
        datos = {"model": modelo, "temperature": 0.2, "max_tokens": 1500,   # los que razonan necesitan margen
                 "messages": [{"role": "user", "content": contenido}]}
        if lista:
            datos["models"] = lista
        r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + clave}, timeout=120, metodo="POST")
        # 429 con código 1305 en Z.ai = ese modelo gratis está saturado: se pasa al siguiente sin esperar
        if r.status == 429 and not (nombre == "zai" and "1305" in r.texto):   # tope por minuto: esperar
            registro(f"[vision] {nombre}: cupo por minuto lleno; espero 40 s")
            time.sleep(40)
            r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + clave}, timeout=120, metodo="POST")
        out, quien = None, ""
        try:
            j = r.json() if r.ok else None
            quien = str((j or {}).get("model") or r.cabecera("x-routed-via") or "")
            if j and any(x in quien.lower() for x in excluir | ({"gemini", "gemma"} if "google" in excluir else set())):
                raise ValueError("modelo excluido")
            msg = j["choices"][0]["message"] if j else {}
            texto = str(msg.get("content") or "")
            out = ia.extraer_json(texto) or ia.extraer_json(msg.get("reasoning_content") or "")
            if out is None and len(texto.strip()) > 20:   # respondió en prosa: vale como descripción
                prosa = re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()
                # …salvo que sea el razonamiento en inglés del modelo («Okay, let's see. The user…»)
                if len(re.findall(r"\b(?:the|let's|okay|user|frames?|panel|I need)\b", prosa, re.I)) < 2:
                    out = {"descripcion": prosa}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            out = None
        d = " ".join(str((out or {}).get("descripcion") or "").split())[:700]
        if d and (idioma.es_ingles(d) or len(re.findall(r"\b(?:the|user|let's|let us|okay|frames?|panel|image|shows?|there is|I need|we see)\b", d, re.I)) >= 3):
            registro(f"[vision] {nombre} ({quien or modelo}) describió en inglés o con su razonamiento: no vale")
            d = ""                                  # (y se prueba el siguiente modelo)
        if d:
            try:
                accion = max(0, min(10, int(round(float((out or {}).get("accion"))))))
            except (TypeError, ValueError):
                accion = None
            try:
                especial = max(0, min(10, int(round(float((out or {}).get("especial"))))))
            except (TypeError, ValueError):
                especial = None
            if not pregunta:
                registro(f"[vision] {nombre} ({quien or modelo}): {d} · acción {accion}")
            return {"descripcion": d, "accion": accion, "especial": especial, "modelo": f"{nombre}/{quien or modelo}"}
        motivo = f"HTTP {r.status}" if r.status else (r.error or "sin respuesta")[:80]
        if r.status:
            motivo += ": " + " ".join(r.texto.split())[:160]
        if r.status == 422 and "vision" in r.texto:
            motivo = "la pasarela no tiene ningún modelo con visión activado (no_vision_model)"
        registro(f"[vision] {nombre} ({modelo}) no sirvió: {motivo}")
        if r.status != 429 and not r.ok:           # cupo lleno o respuesta rara: se vuelve a probar en el siguiente
            caidos.add(nombre + "/" + modelo)
    return None


def describir(imagenes, conf, registro=print):
    """Compatibilidad: solo la descripción ("" si no hay modelo con visión)."""
    v = mirar(imagenes, conf, registro)
    return v["descripcion"] if v else ""
