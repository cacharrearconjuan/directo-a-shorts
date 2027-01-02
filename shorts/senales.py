"""Análisis del directo entero: lo que se ve y lo que se oye, sin descargarlo.

- Vídeo: ffmpeg lee la emisión de Twitch y decodifica solo los fotogramas clave (uno cada
  1-2 s), a 1280×720. De cada uno: movimiento, si sale el minimapa (partida) o no
  (cinemática), si es el menú de pausa (capítulo y misión) y los subtítulos del juego (OCR).
  Un espejo de YouTube ya bajado trae los fotogramas clave cada 6 s o más (el 19-dic el #16 salió
  sin ideas por eso): ahí se decodifica todo y se coge uno por segundo, como con Twitch.
- Audio: la pista de solo audio, volumen segundo a segundo.

Todo se resume en ventanas de 20 s, que es lo que lee la IA.
"""
import collections
import concurrent.futures as cf
import difflib
import math
import os
import queue
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
import time

import cv2
import numpy as np

from . import hls, red

PASO = 20            # segundos por ventana
ANCHO, ALTO = 1280, 720
TROZO = 1200         # segundos por cada ffmpeg (si se corta, se reintenta solo ese trozo)
VIGILANTE = 180      # segundos sin datos = ffmpeg colgado
OCR_TIEMPO = 30      # segundos como mucho por cada lectura de tesseract
OCR_FALLOS_MAX = 8   # lecturas fallidas a partir de las que se deja de leer texto (el resto sigue)
AVISO_CADA = 120     # segundos entre avisos de progreso en el registro
CADA_LOCAL = 1.0     # espejo local (YouTube): un fotograma por segundo, como los clave de Twitch
RE_PTS = re.compile(rb"Parsed_showinfo.*?pts_time:\s*(-?[0-9.]+)")


class FalloAnalisis(Exception):
    pass


# --- Detectores (funciones puras, probadas con fotogramas reales) ---------------------------

def hay_minimapa(gris, cfg):
    """True si se ve el borde del minimapa: es partida (en las cinemáticas desaparece)."""
    h, w = gris.shape
    x0, x1, y0, y1 = int(0.008 * w), int(0.182 * w), int(0.80 * h), int(min(h, 0.985 * h))
    e = cv2.Canny(gris[y0:y1, x0:x1], 30, 90)
    arriba, abajo = int(cfg["arriba"] * h) - y0, int(cfg["abajo"] * h) - y0
    izq, der = int(cfg["izq"] * w) - x0, int(cfg["der"] * w) - x0
    m, margen = max(3, int(0.004 * h)), max(10, int(0.012 * w))

    def horizontal(y):
        sub = e[max(0, y - m):y + m + 1, max(0, izq + margen):max(0, der - margen)]
        return float((sub.max(axis=0) > 0).mean()) if sub.size else 0.0

    def vertical(x):
        sub = e[max(0, arriba + margen):max(0, abajo - margen), max(0, x - m):x + m + 1]
        return float((sub.max(axis=1) > 0).mean()) if sub.size else 0.0

    return min(horizontal(arriba), horizontal(abajo), vertical(izq), vertical(der)) >= cfg.get("umbral", 0.7)


def nitidez(gris):
    """Varianza del laplaciano en el centro: casi 0 en el menú de pausa (fondo desenfocado)."""
    h, w = gris.shape
    c = gris[int(0.3 * h):int(0.8 * h), int(0.35 * w):int(0.65 * w)]
    return float(cv2.Laplacian(c, cv2.CV_64F).var())


def recorte(img, caja):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = caja
    return img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def es_fallo(bgr, conf):
    """Pantalla de misión fallida («HAS FALLADO»): casi todo rojo y letras blancas grandes en el centro.
    Se mira a 160×90: la franja central (40-120 × 35-55) tiene 1600 píxeles."""
    p = cv2.resize(bgr, (160, 90), interpolation=cv2.INTER_AREA).astype(np.int16)
    b, g, r = p[..., 0], p[..., 1], p[..., 2]
    rojo = float(((r > 40) & (r * 10 > g * 18) & (r * 10 > b * 18)).mean())
    c = p[35:55, 40:120]
    blanco = int(((c[..., 0] > 200) & (c[..., 1] > 200) & (c[..., 2] > 200)).sum())
    return rojo >= conf["rojo_min"] and blanco >= conf["blanco_min"]


def fallos(fotos, hueco=4):
    """Segundos en que empieza cada pantalla de «HAS FALLADO» (fotogramas seguidos = un solo fallo)."""
    out, ultimo = [], None
    for f in fotos:
        if f.get("fallo"):
            if ultimo is None or f["t"] - ultimo > hueco:
                out.append(round(f["t"], 1))
            ultimo = f["t"]
    return out


def lineas_de_texto(m, min_letras=6, centrado=0.22):
    """Busca en la máscara (0/1) líneas de letras centradas, como las de los subtítulos.

    Devuelve el recorte de la máscara con esas líneas (sin manchas grandes de cielo, luces o
    interfaz), listo para el OCR, o None. Así tesseract solo lee lo que parece texto: con
    ruido tarda muchísimo y no saca nada útil."""
    n, lab, st, cen = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None
    st, cen = st[1:], cen[1:]
    x, y, w, h, a = st[:, 0], st[:, 1], st[:, 2], st[:, 3], st[:, 4]
    relleno = a / np.maximum(w * h, 1)
    letra = (h >= 7) & (h <= 26) & (w >= 2) & (w <= 30) & (a >= 12) & (relleno >= 0.12) & (relleno <= 0.95)
    idx = np.nonzero(letra)[0]
    if len(idx) < min_letras:
        return None
    hm = float(np.median(h[idx]))
    orden = idx[np.argsort(cen[idx, 1])]
    grupos, actual = [], [orden[0]]
    for k in orden[1:]:
        if cen[k, 1] - cen[actual[-1], 1] <= 0.45 * hm:
            actual.append(k)
        else:
            grupos.append(actual)
            actual = [k]
    grupos.append(actual)
    ancho = m.shape[1]
    buenas = []
    for g in grupos:
        g = np.array(g)
        if len(g) < min_letras:
            continue
        x0, x1 = x[g].min(), (x[g] + w[g]).max()
        densidad = len(g) / max((x1 - x0) / hm, 1)
        alto_linea = (y[g] + h[g]).max() - y[g].min()       # una línea de texto es baja; el ruido
        cy = np.sort(cen[g, 1])                              # encadenado ocupa toda la caja
        dispersion = cy[int(len(cy) * 0.9)] - cy[int(len(cy) * 0.1)]
        if abs((x0 + x1) / 2 - ancho / 2) > centrado * ancho or densidad < 0.45 \
                or alto_linea > 2.2 * hm or dispersion > 0.6 * hm:
            continue
        buenas.append(g)
    if not buenas or len(buenas) > 3:
        return None
    todos = np.concatenate(buenas)
    x0 = max(0, int(x[todos].min()) - int(hm))
    x1 = min(ancho, int((x[todos] + w[todos]).max()) + int(hm))
    y0 = max(0, int(y[todos].min()) - int(hm * 0.6))
    y1 = min(m.shape[0], int((y[todos] + h[todos]).max()) + int(hm * 0.6))
    quitar = np.zeros(n, bool)
    quitar[1:] = (h > 2.2 * hm) | (w > 4 * hm)      # manchas que no son letras
    limpia = m.copy()
    limpia[quitar[lab]] = 0
    return limpia[y0:y1, x0:x1] * 255


def mascara_subtitulos(bgr, caja):
    """Recorte con las líneas de subtítulos (texto blanco centrado), o None si no hay."""
    c = recorte(bgr, caja)
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 2] > 185) & (hsv[..., 1] < 60)).astype(np.uint8)
    frac = float(m.mean())
    if frac < 0.002 or frac > 0.6:
        return None
    return lineas_de_texto(m)


def _tesseract(img, psm=6, tsv=True):
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        return ""
    cmd = ["tesseract", "stdin", "stdout", "-l", "spa", "--psm", str(psm)] + (["tsv"] if tsv else [])
    # Un hilo por tesseract: van varios a la vez y, con OpenMP, se pisan entre ellos.
    p = subprocess.run(cmd, input=buf.tobytes(), capture_output=True, timeout=OCR_TIEMPO,
                       env=dict(red.entorno_minimo(), OMP_THREAD_LIMIT="1"))
    return p.stdout.decode("utf-8", "replace")


_BASURA_BORDES = re.compile(r"^[\W_]+|[^\w.!?¡¿…»\")]+$")


def limpiar_texto(t):
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    t = t.replace("|", " ").replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip()
    t = _BASURA_BORDES.sub("", t).strip()
    return t


def leer_tsv(tsv, ancho, conf_palabra=45, conf_linea=70, centrado=0.25):
    """Líneas de subtítulos fiables de la salida TSV de tesseract: palabras con confianza,
    línea con confianza media alta y centrada (los subtítulos van centrados)."""
    lineas = {}
    for fila in tsv.splitlines()[1:]:
        c = fila.split("\t")
        if len(c) < 12:
            continue
        try:
            conf, x, wd = float(c[10]), int(c[6]), int(c[8])
        except ValueError:
            continue
        texto = c[11].strip()
        if conf < 0 or not texto:
            continue
        l = lineas.setdefault((c[2], c[3], c[4]), {"p": [], "c": [], "x0": 10 ** 9, "x1": -1})
        if conf < conf_palabra:
            continue
        l["p"].append(texto)
        l["c"].append(conf)
        l["x0"], l["x1"] = min(l["x0"], x), max(l["x1"], x + wd)
    out = []
    for clave in sorted(lineas):
        l = lineas[clave]
        if not l["p"]:
            continue
        texto = limpiar_texto(" ".join(l["p"]))
        sin_esp = texto.replace(" ", "")
        if not sin_esp:
            continue
        letras = sum(ch.isalpha() for ch in sin_esp)
        centro = (l["x0"] + l["x1"]) / 2 / max(1, ancho)
        if (statistics.mean(l["c"]) >= conf_linea and len(texto) >= 4 and letras >= 0.6 * len(sin_esp)
                and abs(centro - 0.5) <= centrado and len(re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,}", texto))):
            out.append(texto)
    return limpiar_texto(" ".join(out))


def ocr_subtitulos(mascara):
    img = cv2.resize(mascara, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    _, img = cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)
    return leer_tsv(_tesseract(255 - img), img.shape[1])


def titulo_bonito(t):
    t = limpiar_texto(t)
    if not t:
        return ""
    t = t.lower()
    return t[0].upper() + t[1:]


def ocr_menu(panel, patron):
    """{"capitulo": 4, "mision": "Aventuras de canguro"} si el panel es el del menú de pausa."""
    g = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    lineas = [x.strip() for x in _tesseract(255 - g, tsv=False).splitlines() if x.strip()]
    for i, l in enumerate(lineas):
        m = re.search(patron, l, re.I)
        if m:
            cap = m.group(1) if m.groups() else ""
            mision = titulo_bonito(lineas[i + 1]) if i + 1 < len(lineas) else ""
            return {"capitulo": int(cap) if str(cap).isdigit() else None,
                    "mision": mision if len(mision) >= 3 else ""}
    return None


# --- Lectura de la emisión ---------------------------------------------------------------

def _leer_exacto(f, n):
    trozos, falta = [], n
    while falta:
        b = f.read(falta)
        if not b:
            return None
        trozos.append(b)
        falta -= len(b)
    return b"".join(trozos)


def _leer_trozo(lista, desde, hasta, cada=None):
    """Fotogramas clave de [desde, hasta): (segundo del VOD, imagen BGR 1280×720). Con `cada` (s), en vez
    de los clave se decodifica todo y se coge un fotograma cada `cada` s, con su tiempo real.

    Lee una lista con solo los segmentos de ese trozo (ver hls.py): sin «-ss», así que los
    tiempos de ffmpeg empiezan en el primer segmento y basta con sumarle su inicio."""
    carpeta = tempfile.mkdtemp(prefix="trozo_")
    ruta = os.path.join(carpeta, "trozo.m3u8")
    base = lista.escribir(desde, hasta, ruta)
    if cada:
        saltar, elegir = [], f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{cada:g})',"
    else:
        saltar, elegir = ["-skip_frame", "nokey"], ""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", *hls.ENTRADA, *saltar,
           "-i", ruta, "-map", "0:v:0", "-an",
           "-vf", f"{elegir}scale={ANCHO}:{ALTO}:flags=bilinear,showinfo", "-fps_mode", "passthrough",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, env=red.entorno_minimo())
    tiempos, cola, ultimas = [], queue.Queue(maxsize=6), collections.deque(maxlen=5)

    def errores():
        for linea in p.stderr:
            m = RE_PTS.search(linea)
            if m:
                tiempos.append(float(m.group(1)))
            elif b"Parsed_showinfo" not in linea:
                ultimas.append(linea.decode("utf-8", "replace").strip()[:160])

    def salida():
        tam = ANCHO * ALTO * 3
        while True:
            b = _leer_exacto(p.stdout, tam)
            cola.put(b)
            if b is None:
                return

    hilos = [threading.Thread(target=errores, daemon=True), threading.Thread(target=salida, daemon=True)]
    for h in hilos:
        h.start()
    i = 0
    try:
        while True:
            try:
                b = cola.get(timeout=VIGILANTE)
            except queue.Empty:
                raise FalloAnalisis(f"ffmpeg sin datos {VIGILANTE} s (en el {desde:.0f} s)")
            if b is None:
                break
            espera = time.time()
            while len(tiempos) <= i and time.time() - espera < 5:
                time.sleep(0.01)
            if len(tiempos) <= i:
                raise FalloAnalisis(f"sin tiempo para el fotograma {i} (en el {desde:.0f} s)")
            t = base + tiempos[i]
            i += 1
            if t >= hasta:
                return
            if t >= desde - 0.01:
                yield t, np.frombuffer(b, np.uint8).reshape(ALTO, ANCHO, 3)
        p.wait(timeout=60)
        if p.returncode:
            raise FalloAnalisis(f"ffmpeg terminó con {p.returncode} tras {i} fotogramas: "
                                + red.sin_urls(" | ".join(list(ultimas)[-2:])))
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=30)
        shutil.rmtree(carpeta, ignore_errors=True)


def fotogramas(url, duracion, registro=print, trozo=TROZO):
    """Recorre el VOD por trozos; si un trozo se corta, lo retoma desde donde iba (3 intentos).
    `url` es la lista HLS del vídeo (o un hls.Lista ya cargado)."""
    lista = hls.cargar(url)
    cada = CADA_LOCAL if getattr(lista, "local", False) else None
    t = 0.0
    while t < duracion - 1:
        fin, ultimo, intentos = min(duracion, t + trozo), t, 0
        while ultimo < fin - 1:
            try:
                for ts, img in _leer_trozo(lista, ultimo, fin, cada):
                    if ts + 0.01 < ultimo:
                        continue
                    ultimo = ts + 0.5
                    yield ts, img
                break
            except (FalloAnalisis, hls.FalloHLS, OSError, subprocess.SubprocessError) as e:
                intentos += 1
                if intentos >= 3:
                    registro(f"[analisis] me salto {ultimo:.0f}-{fin:.0f} s tras 3 fallos: {e}")
                    break
                registro(f"[analisis] reintento desde {ultimo:.0f} s: {e}")
                time.sleep(5 * intentos)
        t = fin


RE_META = re.compile(r"(?:pts_time:\s*(-?[0-9.]+))|(?:lavfi\.astats\.Overall\.(RMS_level|Peak_level)=(\S+))")


FINO = 0.05                     # segundos por medida al buscar golpes
RE_FINO = re.compile(r"pts_time:\s*(-?[0-9.]+)|RMS_level=(\S+)")


def _leer_finos(ruta, base, finos):
    """Suma a `finos` ({nº de medida: dB de los agudos}) lo que ffmpeg dejó en `ruta`, y la borra."""
    try:
        with open(ruta, encoding="utf-8", errors="replace") as f:
            k = None
            for linea in f:
                m = RE_FINO.search(linea)
                if not m:
                    continue
                if m.group(1) is not None:
                    k = int(round((base + float(m.group(1))) / FINO))
                elif k is not None:
                    try:
                        v = float(m.group(2))
                    except ValueError:
                        v = -90.0
                    finos[k] = max(-90.0, v) if math.isfinite(v) else -90.0
        os.remove(ruta)
    except (OSError, ValueError):
        pass


def volumen(url, duracion, registro=print, finos=None):
    """{segundo: (rms_db, pico_db)} de la pista de audio (lista HLS o hls.Lista). Si se pasa `finos` (un dict), en la misma
    lectura se guarda ahí el nivel de los agudos cada 0,05 s, para encontrar golpes. Es una ayuda: si ffmpeg no sale con
    las dos medidas, se repite con la de siempre."""
    datos, inicio, intentos = {}, 0.0, 0
    try:
        lista = hls.cargar(url)
    except (hls.FalloHLS, OSError) as e:
        registro(f"[analisis] audio: {e}")
        return datos
    carpeta = tempfile.mkdtemp(prefix="audio_")
    ruta, ruta_finos = os.path.join(carpeta, "audio.m3u8"), os.path.join(carpeta, "finos.txt")
    try:                                            # (la carpeta temporal se borra pase lo que pase)
        while inicio < duracion - 1 and intentos < 3:
            try:
                base = lista.escribir(inicio, duracion + 60, ruta)
            except hls.FalloHLS as e:
                registro(f"[analisis] audio: {e}")
                break
            siempre = ("aresample=16000,asetnsamples=n=16000:p=0,astats=metadata=1:reset=1,"
                       "ametadata=mode=print:file=-")
            # (los graves son el motor y la música: un choque se distingue en los agudos)
            filtros = ["-af", siempre] if finos is None else [
                "-filter_complex", f"[0:a]asplit=2[a][b];[a]{siempre}[x];[b]aresample=16000,highpass=f=1200,"
                f"asetnsamples=n={int(16000 * FINO)}:p=0,astats=metadata=1:reset=1,ametadata=mode=print:"
                f"key=lavfi.astats.Overall.RMS_level:file={ruta_finos}[y]", "-map", "[x]", "-f", "null", "-", "-map", "[y]"]
            cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *hls.ENTRADA, "-i", ruta,
                   *(["-vn"] if finos is None else []), *filtros, "-f", "null", "-"]
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=1,
                                 universal_newlines=True, encoding="utf-8", errors="replace", env=red.entorno_minimo())
            cola = queue.Queue()
            threading.Thread(target=lambda: ([cola.put(x) for x in p.stdout], cola.put(None)), daemon=True).start()
            actual, valores, ok = None, {}, False
            try:
                while True:
                    try:
                        linea = cola.get(timeout=VIGILANTE)
                    except queue.Empty:
                        raise FalloAnalisis("audio sin datos")
                    if linea is None:
                        break
                    m = RE_META.search(linea)
                    if not m:
                        continue
                    if m.group(1) is not None:
                        actual, valores = int(round(base + float(m.group(1)))), {}
                    elif actual is not None:
                        try:
                            v = float(m.group(3))
                        except ValueError:
                            v = -120.0
                        valores[m.group(2)] = max(-120.0, v) if math.isfinite(v) else -120.0
                        if len(valores) == 2:          # llegan en cualquier orden
                            datos[actual] = (round(valores["RMS_level"], 1), round(valores["Peak_level"], 1))
                p.wait(timeout=60)
                ok = p.returncode == 0
            except FalloAnalisis as e:
                registro(f"[analisis] audio: {e}")
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=30)
            if finos is not None:
                _leer_finos(ruta_finos, base, finos)
            if ok:
                break
            if finos is not None and not datos:     # (ni un segundo: que no sea por medir los golpes)
                registro("[analisis] audio: repito sin medir los golpes")
                finos = None
                continue
            intentos += 1
            inicio = float(max(datos) + 1) if datos else inicio
            registro(f"[analisis] audio: reintento desde {inicio:.0f} s")
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)
    return datos


# --- Golpes: dónde puede haber un choque ----------------------------------------------------

def golpes(finos, fotos=(), maximo=200, salto=10.0, separacion=8.0, linea=""):
    """[[segundo, fuerza]] de los golpes secos y sueltos del directo, de más a menos fuerza: dónde mirar por si es un
    choque (de lo que más gusta). Ningún sonido prueba un choque: luego se mira la imagen.
    - golpe: los agudos suben de repente `salto` dB sobre el segundo anterior y siguen altos unas décimas;
    - suelto: una ráfaga (5 subidas en 6 segundos) es un tiroteo, no un choque;
    - y cuenta más si después se para la imagen (el coche frena en seco). `fotos`: los fotogramas con su «acc»;
    - `linea`: la línea de linea_hud. Con ella, solo los de partida: en la prueba del 2-ene, los 80 más fuertes del directo eran
      casi todos de cinemáticas y quedaron 9 para mirar.
    APAGADO desde el 2-ene (golpes.activo): con el #24, los 7 choques conocidos salían del puesto 38 al 391 de 398, detrás de
    puertas, gimnasios y charlas, y de 40 golpes mirados solo 2 eran algo (10 minutos). Falta mirar si se iba conduciendo.
    La idea de medir los golpes de sonido es de highlight-detector (uralozden, MIT); el cálculo es propio."""
    if len(finos) < 200:
        return []
    n = max(finos) + 1
    x = np.full(n, np.nan, dtype=np.float32)
    x[list(finos)] = list(finos.values())
    x = np.where(np.isnan(x), -90.0, x)
    antes = int(round(1.0 / FINO))                  # el segundo de antes, sin el instante del golpe
    fondo = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(x, (antes, 0), mode="edge"), antes)[:n], axis=1)
    sube = x - fondo
    alto = float(np.percentile(x, 75))              # (un ruidito en mitad del silencio no es un golpe)
    junto = int(round(0.15 / FINO))
    subidas, ultima = [], -junto - 1                # dónde empieza cada subida (no su punto más alto, que puede ser el final)
    for k in np.flatnonzero((sube >= salto) & (x >= alto)):
        if k - ultima > junto:
            subidas.append(int(k))
        ultima = int(k)
    tiempos = np.array(subidas, dtype=np.float64) * FINO
    ts = np.array([f["t"] for f in fotos], dtype=np.float64)
    acc = np.array([f.get("acc") or 0.0 for f in fotos], dtype=np.float64)
    medio = float(np.median(acc)) if len(acc) else 0.0
    out = []
    for k, t in zip(subidas, tiempos):
        if linea and linea[int(t):int(t) + 1] not in ("1", "f"):
            continue
        if int(((tiempos >= t - 3) & (tiempos <= t + 3)).sum()) >= 5:
            continue
        cola = x[k + 1:k + 1 + int(round(0.4 / FINO))]
        sigue = float(cola.mean() - fondo[k]) if len(cola) else 0.0
        if sigue < 4:                               # un clic o un disparo suelto: se acaba al momento
            continue
        fuerza = float(sube[k:k + junto + 1].max()) + sigue
        if medio > 0:
            a, d = acc[(ts >= t - 5) & (ts < t - 0.5)], acc[(ts > t + 1) & (ts <= t + 6)]
            if len(a) and len(d):
                fuerza += max(-6.0, min(12.0, 6.0 * (float(a.mean()) - float(d.mean())) / medio))
        out.append([round(float(t), 2), round(fuerza, 1)])
    sueltos = []
    for g in sorted(out, key=lambda g: -g[1]):
        if all(abs(g[0] - h[0]) >= separacion for h in sueltos):
            sueltos.append(g)
    return sueltos[:maximo]


# --- Resumen en ventanas -------------------------------------------------------------------

def linea_hud(fotos, duracion, hueco_max=None):
    """Un carácter por segundo: «1» partida (se ve el minimapa), «0» sin minimapa, «m» menú de
    pausa, «f» pantalla de «HAS FALLADO» (es partida), «?» sin fotograma. Los huecos cortos (fotogramas clave cada 2 s) se rellenan con el
    anterior; los largos se quedan en «?», que el filtro de cinemáticas cuenta como «no».
    Si los fotogramas vienen más separados (una fuente con los clave cada 6 s), se rellena hasta ese
    paso: si no, todo el directo quedaría «sin datos» y se descartarían todos los momentos."""
    if hueco_max is None:
        pasos = [b["t"] - a["t"] for a, b in zip(fotos, fotos[1:]) if b["t"] > a["t"]]
        paso = statistics.median(pasos) if pasos else 2.0
        hueco_max = 2 if paso <= 2.5 else int(math.ceil(paso * 1.3))
    n = max(0, int(math.ceil(duracion)))
    out = ["?"] * n
    for f in fotos:
        s = int(f["t"])
        if 0 <= s < n:
            out[s] = "f" if f.get("fallo") else ("m" if f.get("menu") else ("1" if f.get("hud") else "0"))
    previo, hueco = None, 0
    for s in range(n):
        if out[s] != "?":
            previo, hueco = out[s], 0
        elif previo is not None and hueco < hueco_max:
            out[s] = previo
            hueco += 1
    return "".join(out)


def _parecido(a, b):
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def eventos_subtitulos(fotos, paso_foto=2.0):
    """Une los subtítulos iguales de fotogramas seguidos: [{t0, t1, texto}]."""
    eventos = []
    for f in fotos:
        txt = f.get("sub") or ""
        if len(txt) < 4:
            continue
        if eventos and f["t"] - eventos[-1]["t1"] <= paso_foto * 1.6 and _parecido(txt, eventos[-1]["texto"]) >= 0.72:
            ev = eventos[-1]
            ev["t1"] = f["t"] + paso_foto
            ev["variantes"].append(txt)
        else:
            eventos.append({"t0": f["t"], "t1": f["t"] + paso_foto, "texto": txt, "variantes": [txt]})
    for ev in eventos:
        # la variante más repetida (y, a igualdad, la más larga): el OCR falla poco a poco
        cuenta = collections.Counter(ev.pop("variantes"))
        ev["texto"] = max(cuenta, key=lambda x: (cuenta[x], len(x)))
        ev["t0"], ev["t1"] = round(ev["t0"], 1), round(ev["t1"], 1)
    return eventos


def misiones(fotos):
    out = []
    for f in fotos:
        m = f.get("menu")
        if not m:
            continue
        if out and out[-1]["mision"] == m.get("mision") and out[-1]["capitulo"] == m.get("capitulo"):
            continue
        out.append({"t": f["t"], "capitulo": m.get("capitulo"), "mision": m.get("mision") or ""})
    return out


def ventanas(fotos, audio, eventos, duracion, paso=PASO):
    n = max(1, math.ceil(duracion / paso))
    por_ventana = collections.defaultdict(list)
    for f in fotos:
        por_ventana[min(n - 1, int(f["t"] // paso))].append(f)
    segundos = sorted(audio)
    rms = {s: audio[s][0] for s in segundos}
    out = []
    for k in range(n):
        t0, t1 = k * paso, min(duracion, (k + 1) * paso)
        fs = por_ventana.get(k, [])
        v = {"t0": t0, "t1": round(t1, 1), "n": len(fs)}
        huds = [f["hud"] for f in fs if "hud" in f]
        v["hud"] = round(sum(huds) / len(huds), 2) if huds else None
        v["menu"] = any(f.get("menu") for f in fs)
        v["fallo"] = any(f.get("fallo") for f in fs)
        v["acc"] = round(statistics.mean(f["acc"] for f in fs), 2) if fs else 0.0
        v["luz"] = round(statistics.mean(f["luz"] for f in fs), 1) if fs else 0.0
        seg = [s for s in range(int(t0), int(math.ceil(t1))) if s in audio]
        if seg:
            v["vol"] = round(statistics.mean(rms[s] for s in seg), 1)
            v["pico"] = max(audio[s][1] for s in seg)
            previos = [rms[s] for s in range(max(0, int(t0) - 120), int(t0)) if s in rms]
            base = statistics.median(previos) if len(previos) >= 20 else v["vol"]
            v["subidon"] = round(max(rms[s] for s in seg) - base, 1)
        else:
            v["vol"], v["pico"], v["subidon"] = None, None, 0.0
        v["textos"] = [ev["texto"] for ev in eventos if ev["t0"] < t1 and ev["t1"] > t0]
        out.append(v)
    return out


def _cronometrado(f, *args):
    t = time.time()
    return f(*args), time.time() - t


def analizar(video_url, audio_url, duracion, perfil, registro=print, procesos=None, oir_golpes=False):
    """Análisis completo. Devuelve un dict serializable (se guarda para no repetirlo). `oir_golpes`: buscar choques por el
    sonido (golpes.activo en config.json)."""
    t_ini = time.time()
    audio, finos = {}, ({} if oir_golpes else None)
    hilo = threading.Thread(target=lambda: audio.update(volumen(audio_url, duracion, registro, finos=finos)), daemon=True)
    hilo.start()
    fotos, pendientes = [], collections.deque()
    # Hilos, no procesos: el trabajo pesado lo hace cada tesseract en su propio proceso, y así
    # no se clona el programa con ffmpeg y sus hilos en marcha.
    procesos = procesos or max(2, os.cpu_count() or 2)
    menu, mini, caja = perfil.get("menu"), perfil.get("minimapa"), perfil["subtitulos"]
    ocr = {"n": 0, "seg": 0.0, "fallos": 0, "activo": True}

    def recoger(limite):
        while len(pendientes) > limite:
            i, clave, fut = pendientes.popleft()
            try:
                r, seg = fut.result(timeout=OCR_TIEMPO * 4)
            except Exception as e:  # un OCR que falla no tumba el análisis
                ocr["fallos"] += 1
                if ocr["fallos"] <= OCR_FALLOS_MAX:
                    registro(f"[analisis] OCR falló en {fotos[i]['t']:.0f} s: {type(e).__name__}")
                if ocr["activo"] and ocr["fallos"] >= OCR_FALLOS_MAX:
                    ocr["activo"] = False
                    registro(f"[analisis] {ocr['fallos']} lecturas fallidas: sigo sin leer subtítulos")
                continue
            ocr["n"] += 1
            ocr["seg"] += seg
            if r:
                fotos[i][clave] = r

    aviso = time.time()
    with cf.ThreadPoolExecutor(max_workers=procesos) as ex:
        previa = None
        for t, bgr in fotogramas(video_url, duracion, registro):
            gris = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            peq = cv2.resize(gris, (64, 36), interpolation=cv2.INTER_AREA).astype(np.int16)
            f = {"t": round(t, 2), "acc": round(float(np.abs(peq - previa).mean()), 2) if previa is not None else 0.0,
                 "luz": round(float(peq.mean()), 1)}
            previa = peq
            if mini:
                f["hud"] = bool(hay_minimapa(gris, mini))
            if perfil.get("fallo") and es_fallo(bgr, perfil["fallo"]):
                f["fallo"] = True
            i = len(fotos)
            fotos.append(f)
            # Menú de pausa: fondo desenfocado (se lee siempre, son pocos). Las cinemáticas oscuras
            # también salen poco nítidas, así que se leen los subtítulos igual y, si es el menú,
            # se descartan al final. Si el OCR falla mucho, se dejan de leer los subtítulos.
            if menu and nitidez(gris) < menu["nitidez_max"]:
                pendientes.append((i, "menu", ex.submit(_cronometrado, ocr_menu,
                                                        recorte(bgr, menu["panel"]).copy(), menu["patron"])))
            if ocr["activo"]:
                m = mascara_subtitulos(bgr, caja)
                if m is not None:
                    pendientes.append((i, "sub", ex.submit(_cronometrado, ocr_subtitulos, m)))
            recoger(64)
            if time.time() - aviso >= AVISO_CADA:
                aviso = time.time()
                pasado = aviso - t_ini
                media = ocr["seg"] / ocr["n"] if ocr["n"] else 0.0
                registro(f"[analisis] {t / 60:.0f} de {duracion / 60:.0f} min · {len(fotos)} fotogramas · "
                         f"{t / max(pasado, 1):.1f}× tiempo real · OCR {ocr['n']} ({media:.2f} s de media, "
                         f"{len(pendientes)} en cola) · audio {len(audio)} s")
        recoger(0)
    hilo.join(timeout=1800)
    for f in fotos:
        if f.get("menu"):
            f.pop("sub", None)            # el pie del menú no es un subtítulo
    eventos = eventos_subtitulos(fotos)
    linea = linea_hud(fotos, duracion) if mini else ""
    try:
        sonados = golpes(finos, fotos, linea=linea) if finos else []
    except Exception as e:  # buscar golpes es una ayuda: nunca tumba el análisis
        sonados = []
        registro(f"[analisis] no pude buscar golpes ({type(e).__name__})")
    res = {"duracion": duracion, "paso": PASO, "fotogramas": len(fotos), "segundos_audio": len(audio),
           "misiones": misiones(fotos), "subtitulos": eventos, "fallos": fallos(fotos),
           "ventanas": ventanas(fotos, audio, eventos, duracion), "golpes": sonados,
           "hud": bool(mini), "linea_hud": linea,
           "tardo": int(time.time() - t_ini), "ocr": {k: ocr[k] for k in ("n", "fallos")}}
    registro(f"[analisis] hecho en {res['tardo'] // 60} min: {len(fotos)} fotogramas, {len(eventos)} subtítulos, "
             f"{len(res['misiones'])} vistas de menú, {len(res['fallos'])} «HAS FALLADO», {len(audio)} s de audio, " + (f"{len(sonados)} golpes, " if oir_golpes else "") + f"{ocr['n']} lecturas de texto")
    if len(fotos) < duracion / 30:
        raise FalloAnalisis(f"muy pocos fotogramas ({len(fotos)}) para {duracion / 60:.0f} min")
    return res
