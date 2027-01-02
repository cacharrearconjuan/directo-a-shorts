"""Mirar de verdad la imagen antes de poner título.

La IA que elige los momentos solo lee subtítulos y números: si un personaje dice «tú te peleas
con tigres», no sabe si sale un tigre. Aquí se sacan fotogramas del clip y:
- se lee el cartel de la pantalla roja («ELIMINADO» = te matan; «HAS FALLADO» = misión fallida);
- se le pide a un modelo con visión que diga qué se ve y si hay acción. Primero Gemini con la clave propia
  de AI Studio (Flash-Lite y Flash: la única excepción a «nada de Google», decisión de Juan del 20-dic);
  luego super-ia (FreeLLMAPI manda las peticiones con imagen solo a sus modelos con visión), GLM-4.6V Flash
  de Z.ai con su clave (ZAI_API_KEY), Groq u OpenRouter directos. En esos, nunca Google.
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
                        "-vf", f"scale={ancho}:-2", "-q:v", "3", ruta_jpg], capture_output=True, timeout=120,
                       env=red.entorno_minimo())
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
    """Hasta 20 fotogramas en una sola imagen (2×2 hasta 4, 3×3 hasta 9, 4×3 hasta 12, 5×4 hasta 20; en orden de lectura).
    Una sola imagen porque varias imágenes por petición dan HTTP 400 en algunos modelos."""
    fotos = [i for i in imagenes if i is not None][:20]
    if not fotos:
        return None
    if len(fotos) == 1:
        return cv2.resize(fotos[0], (ancho or 480, (ancho or 480) * 9 // 16), interpolation=cv2.INTER_AREA)
    cols = 2 if len(fotos) <= 4 else 3 if len(fotos) <= 9 else 4 if len(fotos) <= 12 else 5
    ancho = ancho or (480 if cols == 2 else 400 if cols < 5 else 384)
    fotos = [cv2.resize(i, (ancho, ancho * 9 // 16), interpolation=cv2.INTER_AREA) for i in fotos]
    for k, f in enumerate(fotos, 1):                # número en cada celda: el orden no se confunde
        cv2.rectangle(f, (0, 0), (34, 30), (0, 0, 0), -1)
        cv2.putText(f, str(k), (8, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2, cv2.LINE_AA)
    while len(fotos) % cols:
        fotos.append(np.zeros_like(fotos[0]))
    filas = [np.hstack(fotos[k:k + cols]) for k in range(0, len(fotos), cols)]
    return np.vstack(filas)


def guardar_fotos(m, pares):
    """Deja en el candidato `m` los fotogramas que se le acaban de mirar, en pequeño y con su segundo (None si no se sabe),
    para enseñárselos al juez. Solo en memoria: «_fotos» se quita antes de guardar nada."""
    for t, f in pares:
        if isinstance(f, np.ndarray):
            m.setdefault("_fotos", []).append((t, cv2.resize(f, (320, 180), interpolation=cv2.INTER_AREA)))


def imagen_juez(c, maximo=6):
    """Los fotogramas de un candidato en una sola imagen (JPEG en base64) para el juez: solo los que caen dentro de lo que
    saldría en el Short, repartidos, con el primero, el último y, si lo hay, el del golpe. None si no tiene."""
    trozos = c.get("trozos") or [[c.get("inicio") or 0, c.get("fin") or 0]]
    fotos = sorted((x for x in c.get("_fotos") or [] if x[0] is None or any(a - 1 <= x[0] <= b + 1 for a, b in trozos)),
                   key=lambda x: x[0] or 0)
    if not fotos:
        return None
    if len(fotos) > maximo:
        quedan = {round(k * (len(fotos) - 1) / (maximo - 1)) for k in range(maximo)}
        if c.get("golpe") is not None:
            g = min(range(len(fotos)), key=lambda k: abs((fotos[k][0] or 0) - c["golpe"] - 0.6))
            if g not in quedan:
                medios = quedan - {0, len(fotos) - 1}
                quedan = (quedan - {min(medios, key=lambda k: abs(k - g))}) | {g}
        fotos = [fotos[k] for k in sorted(quedan)]
    return _jpg(mosaico([f for _, f in fotos], ancho=320))


PREGUNTA = ("Es una imagen con uno o varios fotogramas de un clip de una partida de un videojuego (si son "
            "varios, van numerados en la esquina en el orden en que pasan: izquierda a derecha y de arriba abajo). Responde en castellano de "
            "España. «descripcion»: una o dos frases cortas con lo que se ve: quién o qué aparece (personas, "
            "animales, vehículos) y qué está pasando; solo lo que se distingue con claridad, sin suponer. "
            "«accion»: de 0 a 10, cuánta acción hay (0 = caminar, hablar o un menú; 3 = solo conducir, aunque "
            "sea deprisa o de noche, sin que pase nada más; 5 = esconderse o huir a pie; 8 o más = choque, "
            "vuelco, atropello, robo o bajarse del coche a pelear; 10 = tiroteo, ataque o persecución con golpes). Responde solo JSON: "
            "{\"descripcion\": \"...\", \"accion\": 0}")


def _intentos(conf):
    """(nombre, url, clave, modelo, lista_de_modelos) en orden: super-ia, Gemini (clave propia), Z.ai, Groq,
    OpenRouter."""
    excluir = {x.lower() for x in (conf.get("vision") or {}).get("excluir_autores", ["google"])}
    out = []
    # Primero Gemini con la clave propia de AI Studio, por «vision_prioridad» (Flash-Lite: 15 por minuto y 500 al
    # día cada uno; luego Flash): la única excepción a «nada de Google» (Juan, 20-dic). Detrás, super-ia,
    # Z.ai, Groq y OpenRouter
    PERMITE_GOOGLE.clear()                          # (se rellena de nuevo cada vez: nada de una llamada anterior)
    propios = [p for p in conf["ia"]["proveedores"]
               if p.get("permitir_google") and p.get("vision") and ia._url(p) and ia._clave(p)]
    for p in sorted(propios, key=lambda p: p.get("vision_prioridad", 99)):
        out.append((p["nombre"], ia._url(p), ia._clave(p), p["vision"], None))
        PERMITE_GOOGLE.add(p["nombre"])
        SEPARACION[p["nombre"]] = float(p.get("separacion") or 0)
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
                       capture_output=True, timeout=180, env=red.entorno_minimo())
        fotos = sorted(x for x in os.listdir(tmp) if x.endswith(".jpg"))
        return [cv2.imread(os.path.join(tmp, x)) for x in fotos][:n]
    except (hls.FalloHLS, OSError, subprocess.SubprocessError):
        return []
    finally:
        import shutil  # noqa: WPS433
        shutil.rmtree(tmp, ignore_errors=True)


def tiempos_clip(ini, fin, fijos=(), n=9, final_s=12.0, finales=3):
    """Hasta n instantes para mirar un clip de partida: los `fijos` (p. ej., justo antes de cada fallo),
    uno al principio (+2 s, el contexto), `finales` en los últimos `final_s` segundos (el desenlace y el
    posible cartel) y el resto repartidos por el medio. Antes eran todos iguales de separados y el final,
    que es lo que decide si el clip vale, salía con uno o dos fotogramas."""
    ini, fin = float(ini), float(fin)
    d = max(1.0, fin - ini)
    fijos = sorted(t for t in fijos if ini <= t <= fin)[:n]
    resto = n - len(fijos)
    if resto <= 0:
        return fijos
    finales = min(finales, max(0, resto - 1))
    out = [min(fin - 0.5, ini + 2.0)]
    cola0 = max(ini + 2.5, fin - final_s)
    out += [cola0 + (fin - 0.5 - cola0) * (k + 1) / finales for k in range(finales)] if finales else []
    medio = resto - len(out)
    a, b = ini + 2.0, cola0
    if medio > 0 and b > a:
        out += [a + (b - a) * (k + 1) / (medio + 1) for k in range(medio)]
    elif medio > 0:
        out += [ini + d * (k + 0.5) / medio for k in range(medio)]
    return sorted(fijos + out)[:n]


def distintos(fotos, n=9, umbral=3.5, minimo=4):
    """Quita los fotogramas casi iguales al anterior que se queda (una pantalla quieta en un tutorial):
    se queda siempre el primero y el último y, si sobran, los reparte por igual. Diferencia media en gris
    a 64×36, de 0 a 255. Con 6 se quedaban en 2 las pantallas oscuras en las que solo cambia texto (terminal,
    menús): ahora 3,5 y, si quedan menos de `minimo`, se completan repartidos."""
    fotos = [f for f in fotos if f is not None]
    if len(fotos) <= 2:
        return fotos
    peq = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA).astype(np.int16)
           for f in fotos]
    quedan = [0]
    for k in range(1, len(fotos) - 1):
        if float(np.abs(peq[k] - peq[quedan[-1]]).mean()) >= umbral:
            quedan.append(k)
    if len(fotos) - 1 not in quedan:
        quedan.append(len(fotos) - 1)
    if len(quedan) < min(minimo, n, len(fotos)):
        quedan = sorted(set(quedan) | {round(k * (len(fotos) - 1) / (minimo - 1)) for k in range(minimo)})
    if len(quedan) > n:
        quedan = [quedan[round(k * (len(quedan) - 1) / (n - 1))] for k in range(n)]
    return [fotos[k] for k in quedan]


def fotogramas_distintos(url_video, t, duracion, n=9, muestras=24):
    """n fotogramas de [t, t+duracion) sin repetir la misma pantalla (para los tutoriales)."""
    return distintos(fotogramas_tramo(url_video, t, duracion, n=muestras), n=n)


def fotogramas_video(ruta, n=9):
    """n fotogramas repartidos de la zona del juego de un Short ya montado (1080×608 en el centro)."""
    from . import montaje
    tmp = tempfile.mkdtemp(prefix="short_")
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", ruta],
                           capture_output=True, text=True, timeout=60, env=red.entorno_minimo())
        dur = float(p.stdout.strip() or 0)
        fotos = []
        for k in range(n):
            t = dur * (k + 0.5) / n
            salida = os.path.join(tmp, f"{k}.jpg")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{t:.2f}", "-i", ruta,
                            "-frames:v", "1", "-vf",
                            f"crop={montaje.ANCHO}:{montaje.ALTO_JUEGO}:0:{montaje.Y_JUEGO},scale=640:-2", salida],
                           capture_output=True, timeout=60, env=red.entorno_minimo())
            fotos.append(cv2.imread(salida))
        return [f for f in fotos if f is not None]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    finally:
        import shutil  # noqa: WPS433
        shutil.rmtree(tmp, ignore_errors=True)


COMPROBAR = ("Es una imagen con varios fotogramas en orden (izquierda a derecha, arriba abajo) de un Short de un "
             "videojuego. Di en castellano de España, en dos frases, qué se ve en concreto: lugar, personajes, "
             "animales o vehículos y qué hacen. Solo lo que se ve con claridad. Responde solo JSON: "
             "{\"descripcion\": \"...\", \"accion\": 0}")


EXPLORAR = ("Es una imagen con varios fotogramas seguidos (izquierda a derecha, arriba abajo) de un minuto de una "
            "partida de GTA 6. Responde en castellano de España. «descripcion»: qué pasa en concreto, en una o "
            "dos frases: dónde están, quién o qué aparece y qué hace. Fíjate sobre todo en lo que haría único "
            "este minuto: animales, vehículos raros (avión, helicóptero, barco, moto de agua…), lugares "
            "llamativos, accidentes absurdos, algo gracioso o fuera de lo normal. Solo lo que se ve con claridad. "
            "«accion»: 0-10. «especial»: 0-10, cuánto se distingue este minuto del resto de una partida normal "
            "(0 = conducir o andar como siempre). Responde solo JSON: "
            "{\"descripcion\": \"...\", \"accion\": 0, \"especial\": 0}")


PERMANENTES = {400, 401, 403, 404, 422}     # no se arreglan reintentando: el modelo queda fuera del trabajo
_enfriando = {}                             # "nombre/modelo" -> hasta cuándo no se le pregunta (s epoch)


def _enfriar(clave_modelo, segundos):
    _enfriando[clave_modelo] = max(_enfriando.get(clave_modelo, 0), time.time() + segundos)


def mirar(imagenes, conf, registro=print, caidos=None, pregunta=None, preferir=None, vueltas=None):
    """{"descripcion": str, "accion": 0-10 o None, "modelo": str, "bruto": dict} de lo que se ve, o None si
    no hay ningún modelo con visión que responda. `caidos` (set) recuerda los que fallaron sin remedio en esta
    ejecución (clave mal, modelo que no existe…). Un fallo pasajero (502/503/504, tiempo agotado, saturado)
    solo aparta al modelo unos minutos: el 19-dic, un 502 lo dejaba fuera de todo el trabajo y el #16 se quedó
    sin visión en 3 de sus 5 ideas. Si no queda ninguno libre, se espera y se da otra vuelta (`vueltas`)."""
    img = mosaico(imagenes)
    if img is None:
        return None
    # Una sola imagen: hay modelos con visión que solo admiten una por petición.
    contenido = [{"type": "text", "text": pregunta or PREGUNTA},
                 {"type": "image_url", "image_url": {"url": _jpg(img)}}]
    intentos, excluir = _intentos(conf)
    ia._al_dia()                                    # (un trabajo que pasa de las 9:00 de España: cupos nuevos)
    if preferir:
        intentos.sort(key=lambda x: x[0] != preferir)
    caidos = caidos if caidos is not None else set()
    cv = conf.get("vision") or {}
    vueltas = max(1, int(vueltas or cv.get("vueltas", 3)))
    enfriar = float(cv.get("enfriar_s", 180))
    if not [x for x in intentos if x[0] + "/" + x[3] not in caidos]:
        registro("[vision] no hay ningún modelo con visión disponible; el título se hace sin mirar la imagen")
        return None

    def clave(x):
        return x[0] + "/" + x[3]

    def hasta(x):                                   # (el minuto lleno de un Gemini puede venir del texto)
        g = ia.GOOGLE["enfria"].get(x[3], 0) if x[0] in PERMITE_GOOGLE else 0
        return max(_enfriando.get(clave(x), 0), g)

    def gastado(x):
        return x[0] in PERMITE_GOOGLE and (ia.GOOGLE["clave_mal"] or x[3] in ia.GOOGLE["agotados"])
    for vuelta in range(vueltas):
        vivos = [x for x in intentos if clave(x) not in caidos and not gastado(x)]
        if not vivos:
            break
        libres = [x for x in vivos if hasta(x) <= time.time()]
        if not libres and vueltas == 1:
            break                                   # modo rápido (tras dos fallos seguidos): sin esperar
        if not libres:
            # Antes se dormía y se gastaba la vuelta sin probar nada (y a la siguiente seguían enfriándose):
            # ahora se espera al primero que se libera y se prueba en esta misma vuelta (lo vio Gemini)
            falta = min(hasta(x) for x in vivos) - time.time()
            espera = min(90.0, max(1.0, falta))
            registro(f"[vision] ningún modelo libre ahora; espero {espera:.0f} s (vuelta {vuelta + 1} de {vueltas})")
            time.sleep(espera)
            libres = ([x for x in vivos if hasta(x) <= time.time()]
                      or [min(vivos, key=lambda x: hasta(x))])
        hecho = _probar_modelos(libres, contenido, excluir, caidos, enfriar, pregunta, registro)
        if hecho:
            return hecho
    return None


PERMITE_GOOGLE = set()                              # proveedores con permiso para responder con Gemini
SEPARACION = {}                                     # segundos mínimos entre llamadas (Gemini Flash: ~5 por minuto)
_ultima = {}
# Palabras del razonamiento en inglés de un modelo («Okay, let's see. The user…»). Se cuentan distintas (no
# repeticiones) y sin «panel», que en los tutoriales en castellano sale mucho (auditoría del 20-dic)
_INGLES = re.compile(r"\b(the|user|let's|let us|okay|frames?|image|shows?|there is|I need|we see)\b", re.I)


def _ingles(texto):
    return {m.lower() for m in _INGLES.findall(texto or "")}


def _probar_modelos(intentos, contenido, excluir, caidos, enfriar, pregunta, registro):
    for nombre, url, clave, modelo, lista in intentos:
        datos = {"model": modelo, "temperature": 0.2, "max_tokens": 1500,   # los que razonan necesitan margen
                 "messages": [{"role": "user", "content": contenido}]}
        if lista:
            datos["models"] = lista
        google = nombre in PERMITE_GOOGLE
        if google:
            datos["max_tokens"] = 6000              # Gemini cuenta lo que razona dentro del tope
            # El cupo de cada modelo es el mismo para el texto y la visión: se mira el registro común de ia.py
            if not ia.google_libre(modelo):
                if ia.GOOGLE["clave_mal"] or modelo in ia.GOOGLE["agotados"]:
                    caidos.add(nombre + "/" + modelo)
                continue
            ia.google_turno(modelo, SEPARACION.get(nombre, 0))
        else:
            espera = SEPARACION.get(nombre, 0) - (time.time() - _ultima.get(nombre, 0))
            if espera > 0:
                time.sleep(espera)
            _ultima[nombre] = time.time()
        r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + clave}, timeout=120, metodo="POST")
        if r.status == 429 and ia.cupo_diario(r.texto):   # sin cupo hasta mañana: ni esperar ni insistir hoy
            registro(f"[vision] {nombre}: sin cupo hasta mañana; no lo vuelvo a pedir en este trabajo")
            caidos.add(nombre + "/" + modelo)
            if google:
                ia.google_agotado(modelo)           # (y el texto tampoco lo pide ya)
            continue
        # 429 con código 1305 en Z.ai = ese modelo gratis está saturado: se pasa al siguiente sin esperar
        if r.status == 429 and not (nombre == "zai" and "1305" in r.texto):   # tope por minuto: esperar
            espera = 40.0
            if google:                              # Gemini: lo que diga Retry-After, entre 20 y 65 s
                espera = ia.espera_429(r.cabecera("retry-after"), SEPARACION.get(nombre, 0))
            registro(f"[vision] {nombre}: cupo por minuto lleno; espero {espera:.0f} s")
            time.sleep(espera)
            _ultima[nombre] = time.time()
            if google:
                ia.GOOGLE["ultima"][modelo] = time.time()
            r = red.pedir(url, datos=datos, cabeceras={"Authorization": "Bearer " + clave}, timeout=120, metodo="POST")
            if r.status == 429 and google:
                if ia.cupo_diario(r.texto):         # ahora sí dice que es el del día
                    registro(f"[vision] {nombre}: sin cupo hasta mañana; paso al siguiente modelo")
                    caidos.add(nombre + "/" + modelo)
                    ia.google_agotado(modelo)
                else:                               # otra ráfaga: se aparta 60-90 s (no todo el trabajo)
                    registro(f"[vision] {nombre}: sigue con el minuto lleno; lo aparto un rato y paso al siguiente")
                    ia.google_enfriar(modelo)
                    _enfriar(nombre + "/" + modelo, ia.ENFRIAR_MINUTO)
                continue
        out, quien = None, ""
        try:
            j = r.json() if r.ok else None
            quien = str((j or {}).get("model") or r.cabecera("x-routed-via") or "")
            if j and not google and any(
                    x in quien.lower() for x in excluir | ({"gemini", "gemma"} if "google" in excluir else set())):
                registro(f"[vision] {nombre}: respondió un modelo excluido ({quien}); no vale")
                _enfriar(nombre + "/" + modelo, min(enfriar, 60))
                continue
            msg = j["choices"][0]["message"] if j else {}
            texto = str(msg.get("content") or "")
            out = ia.extraer_json(texto) or ia.extraer_json(msg.get("reasoning_content") or "")
            if out is None and len(texto.strip()) > 20:   # respondió en prosa: vale como descripción
                prosa = re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()
                # …salvo que sea el razonamiento en inglés del modelo («Okay, let's see. The user…»)
                if len(_ingles(prosa)) < 2:
                    out = {"descripcion": prosa}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            out = None
        d = " ".join(str((out or {}).get("descripcion") or "").split())[:700]
        if d and (idioma.es_ingles(d) or len(_ingles(d)) >= 3):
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
            return {"descripcion": d, "accion": accion, "especial": especial, "modelo": f"{nombre}/{quien or modelo}",
                    "bruto": out if isinstance(out, dict) else {}}
        motivo = f"HTTP {r.status}" if r.status else (r.error or "sin respuesta")[:80]
        if r.status:
            motivo += ": " + " ".join(r.texto.split())[:160]
        if r.status == 422 and "vision" in r.texto:
            motivo = "la pasarela no tiene ningún modelo con visión activado (no_vision_model)"
        registro(f"[vision] {nombre} ({modelo}) no sirvió: {red.sin_urls(motivo)}")   # (sin direcciones)
        if google and r.status == 503:
            ia.google_enfriar(modelo, 85)           # saturado: ni visión ni texto lo vuelven a pedir en 85 s
        if r.status in PERMANENTES:                 # clave mal, modelo que no existe, sin modelos con visión…
            caidos.add(nombre + "/" + modelo)
            if google and r.status in (401, 403):   # la misma clave de AI Studio: fuera todos los Gemini
                ia.GOOGLE["clave_mal"] = True
        elif not r.ok:                              # pasajero (5xx, tiempo agotado, saturado): unos minutos
            _enfriar(nombre + "/" + modelo, enfriar if r.status != 429 else min(enfriar, 120))
        else:                                       # contestó, pero en inglés o solo su razonamiento
            _enfriar(nombre + "/" + modelo, min(enfriar, 60))
    return None
