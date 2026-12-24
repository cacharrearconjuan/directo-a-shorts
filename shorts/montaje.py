"""Montaje del Short: vertical 1080×1920 con el juego entero en el centro, fondo difuminado,
título arriba y los subtítulos del juego en grande debajo. Y un filtro de desnudos.
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import time

from . import hls, red

ANCHO, ALTO = 1080, 1920
ALTO_JUEGO = 608                     # 1080 de ancho a 16:9
Y_JUEGO = (ALTO - ALTO_JUEGO) // 2   # 656
MARCA = "● DIRECTO CON JUAN"


class FalloMontaje(Exception):
    pass


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍⬀-⯿]")


def escapar_ass(t):
    """Texto seguro para ASS. Sin emojis: la fuente del vídeo los pinta en blanco y negro
    (en el título de YouTube sí se quedan)."""
    t = _EMOJI.sub("", str(t or "")).replace("\\", "").replace("{", "(").replace("}", ")")
    return " ".join(t.split())


def _tiempo_ass(s):
    s = max(0.0, float(s))
    h, m = int(s // 3600), int(s % 3600 // 60)
    return f"{h}:{m:02d}:{s % 60:05.2f}"


def juego(recorte=0.0):
    """(alto, y) de la franja del juego. Con `recorte` (0-0,15 por cada lado, solo en los tutoriales del canal
    principal) se quitan los márgenes laterales y la pantalla sale más grande en el móvil (Gemini, 20-dic)."""
    r = max(0.0, min(0.15, float(recorte or 0)))
    alto = int(round(ALTO_JUEGO / (1 - 2 * r) / 2)) * 2
    return alto, (ALTO - alto) // 2


AMARILLO, BLANCO = r"{\c&H00FFFF&}", r"{\c&HFFFFFF&}"


def golpes(palabras, maximo=4, hueco=0.7):
    """Las palabras de Whisper en golpes cortos de 2 a 4 (se corta en una pausa o tras un signo)."""
    grupos, g = [], []
    for a, b, w in palabras:
        if g and (len(g) >= maximo or a - g[-1][1] > hueco or (len(g) >= 2 and re.search(r"[.,;:?!…]$", g[-1][2]))):
            grupos.append(g)
            g = []
        g.append((a, b, w))
    if g:
        grupos.append(g)
    return grupos


def _eventos_palabras(palabras, duracion):
    """Subtítulos palabra a palabra: cada golpe de 2-4 palabras en pantalla y la que se dice, en amarillo."""
    pal = [(max(0.0, float(a)), max(0.0, float(b)), str(w)) for a, b, w in palabras
           if float(a) < duracion and escapar_ass(w)]
    grupos, ev = golpes(pal), []
    for k, g in enumerate(grupos):
        ini = g[0][0]
        siguiente = grupos[k + 1][0][0] if k + 1 < len(grupos) else duracion
        fin = min(duracion, g[-1][1] + 0.5, siguiente)
        # Como poco 0,3 s, pero nunca encima del golpe siguiente: dos eventos a la vez se apilan en pantalla
        fin = min(siguiente, max(fin, min(duracion, ini + 0.3)))
        for j, (a, _, _) in enumerate(g):
            t0 = ini if j == 0 else a
            t1 = g[j + 1][0] if j + 1 < len(g) else fin
            t0, t1 = max(ini, min(t0, fin)), max(ini, min(t1, fin))
            if t1 - t0 < 0.04:
                continue
            texto = " ".join(AMARILLO + escapar_ass(w) + BLANCO if i == j else escapar_ass(w)
                             for i, (_, _, w) in enumerate(g))
            ev.append(f"Dialogue: 0,{_tiempo_ass(t0)},{_tiempo_ass(t1)},Pal,,0,0,0,,{texto}")
    return ev


def ass(titulo, subtitulos, duracion, marca=MARCA, palabras=None, titulo_s=None, recorte=0.0):
    """Texto ASS con la marca, el título y los subtítulos. Con `palabras` (inicio, fin, palabra) de Whisper, en
    golpes de 2-4 palabras con la que se dice resaltada (más retención que bloques largos); si no, como siempre.
    `titulo_s`: el título solo los primeros segundos (si no, todo el clip)."""
    alto, y = juego(recorte)
    # Sin la marca de arriba (canal principal), el título sube para no pisar la pantalla del tutorial aunque ocupe
    # 3 o 4 líneas, más con el recorte, que la sube (Gemini, 20-dic). Con la marca, donde siempre
    margen_titulo = 320 if marca else min(320, max(150, y - 340))
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ANCHO}
PlayResY: {ALTO}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Marca,DejaVu Sans,40,&H003C3CFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,2,0,1,3,0,8,60,60,250,1
Style: Titulo,DejaVu Sans,70,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,6,2,8,70,70,{margen_titulo},1
Style: Sub,DejaVu Sans,54,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,5,1,8,70,70,{y + alto + 36},1
Style: Pal,DejaVu Sans,66,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,6,2,8,60,60,{y + alto + 40},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    fin = _tiempo_ass(duracion)
    fin_t = _tiempo_ass(min(duracion, float(titulo_s))) if titulo_s and float(titulo_s) > 0 else fin
    ev = ([f"Dialogue: 0,{_tiempo_ass(0)},{fin},Marca,,0,0,0,,{marca}"] if marca else []) + \
         [f"Dialogue: 0,{_tiempo_ass(0)},{fin_t},Titulo,,0,0,0,,{escapar_ass(titulo)}"]
    ev_pal = _eventos_palabras(palabras, duracion) if palabras and len(palabras) >= 3 else []
    if ev_pal:                                      # (si no sale ninguno, los subtítulos de siempre)
        return cab + "\n".join(ev + ev_pal) + "\n"
    for s in subtitulos:
        t0, t1 = max(0.0, s["t0"]), min(duracion, s["t1"])     # recortado al clip antes de mirar si dura poco
        if t1 - t0 < 0.4:
            continue
        ev.append(f"Dialogue: 0,{_tiempo_ass(t0)},{_tiempo_ass(t1)},Sub,,0,0,0,,{escapar_ass(s['texto'])}")
    return cab + "\n".join(ev) + "\n"


def escapar_filtro(valor):
    """Un valor (una ruta) dentro de -filter_complex, con los dos escapes de ffmpeg: el de la opción
    (\\ ' :) y el del grafo (\\ ' [ ] , ;). Sin esto, una carpeta con «:», «,» o corchetes rompe el filtro
    (por ejemplo C:\\… en Windows; lo vio Antigravity el 20-dic). Probado con ffmpeg."""
    v = re.sub(r"([\\':])", r"\\\1", str(valor))
    return re.sub(r"([\\'\[\],;])", r"\\\1", v)


def comando(entrada, desplazamiento, duracion, ruta_ass, salida, recorte=0.0):
    """`entrada` es una lista recortada (hls.Lista.escribir) y `desplazamiento`, el segundo de esa lista en
    que empieza el clip. El recorte va DENTRO del filtro (trim + setpts) y antes de quemar el texto (ass)
    y de medir el volumen (loudnorm). Antes era un «-ss» de salida, que recorta después del filtro: el
    texto se quemaba con los tiempos de la lista, así que los subtítulos salían adelantados `desplazamiento`
    segundos y el título desaparecía antes de acabar (lo vio Gemini el 19-dic; comprobado con ffmpeg). El
    vídeo de juego se encaja sin deformarlo si no es 16:9."""
    d0 = max(0.0, float(desplazamiento))
    d1 = d0 + float(duracion)
    alto, y = juego(recorte)
    r = max(0.0, min(0.15, float(recorte or 0)))
    corte = f"crop=iw*{1 - 2 * r:.4f}:ih," if r else ""
    filtro = (f"[0:v]trim=start={d0:.3f}:end={d1:.3f},setpts=PTS-STARTPTS,split=2[v1][v2];"
              f"[v1]scale={ANCHO}:{ALTO}:force_original_aspect_ratio=increase,crop={ANCHO}:{ALTO},"
              f"scale=270:480,boxblur=6:2,scale={ANCHO}:{ALTO},eq=brightness=-0.12[fondo];"
              f"[v2]{corte}scale={ANCHO}:{alto}:force_original_aspect_ratio=decrease[juego];"
              f"[fondo][juego]overlay=(W-w)/2:{y}+({alto}-h)/2,ass=filename={escapar_filtro(ruta_ass)},setsar=1[v];"
              f"[0:a]atrim=start={d0:.3f}:end={d1:.3f},asetpts=PTS-STARTPTS,"
              f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *hls.ENTRADA,
            "-i", entrada, "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", salida]


def montar(entrada, inicio, duracion, titulo, subtitulos, salida, registro=print, intentos=3, marca=MARCA,
           palabras=None, titulo_s=None, recorte=0.0):
    """Monta el Short leyendo solo ese trozo de la emisión. Reintenta si se corta la red.
    `entrada` es la lista HLS del vídeo (o un hls.Lista ya cargado)."""
    carpeta = os.path.dirname(os.path.abspath(salida))
    os.makedirs(carpeta, exist_ok=True)
    base_nombre = os.path.splitext(os.path.basename(salida))[0]
    ruta_ass = os.path.join(carpeta, base_nombre + ".ass")
    ruta_lista = os.path.join(carpeta, base_nombre + ".m3u8")
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write(ass(titulo, subtitulos, duracion, marca, palabras=palabras, titulo_s=titulo_s, recorte=recorte))
    ultimo = ""
    for i in range(intentos):
        t0 = time.time()
        try:
            lista = hls.cargar(entrada)
            base = lista.escribir(inicio, inicio + duracion + 1, ruta_lista)
            p = subprocess.run(comando(ruta_lista, inicio - base, duracion, ruta_ass, salida, recorte=recorte),
                               capture_output=True, text=True, timeout=1800, env=red.entorno_minimo())
        except (hls.FalloHLS, OSError, subprocess.SubprocessError) as e:
            ultimo = f"{type(e).__name__}: {e}"[:200]
            registro(f"[montaje] intento {i + 1} falló: {red.sin_urls(ultimo)}")
            time.sleep(10 * (i + 1))
            continue
        real = duracion_video(salida) if p.returncode == 0 and os.path.exists(salida) else None
        if p.returncode == 0 and real and abs(real - duracion) > 2.5:
            # (un segmento cortado a medias deja un vídeo más corto que pasa de 100 kB: Gemini)
            ultimo = f"duración rara ({real:.1f} s en vez de {duracion:.1f} s)"
            registro(f"[montaje] intento {i + 1} falló: {ultimo}")
            time.sleep(10 * (i + 1))
            continue
        if p.returncode == 0 and real and os.path.getsize(salida) > 100_000:
            registro(f"[montaje] {os.path.basename(salida)} en {int(time.time() - t0)} s "
                     f"({os.path.getsize(salida) / 1e6:.1f} MB)")
            for r in (ruta_lista, ruta_ass):
                try:
                    os.remove(r)
                except OSError:
                    pass
            return salida
        ultimo = (p.stderr or "").strip().splitlines()[-1:] or ["sin detalle"]
        ultimo = ultimo[0][:200]
        registro(f"[montaje] intento {i + 1} falló: {red.sin_urls(ultimo)}")
        time.sleep(10 * (i + 1))
    raise FalloMontaje(red.sin_urls(ultimo))


def duracion_video(ruta):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", ruta],
                       capture_output=True, text=True, timeout=60, env=red.entorno_minimo())
    try:
        return float(p.stdout.strip())
    except ValueError:
        return None


def montar_trozos(entrada, trozos, titulo, subtitulos_de, salida, registro=print, marca=MARCA, palabras_de=None,
                  titulo_s=None, recorte=0.0):
    """Varios trozos del directo seguidos en un solo Short (una racha de intentos). Cada trozo se
    monta igual que un Short normal y luego se pegan (con los tiempos de cada trozo a cero).
    `subtitulos_de(a, b)` da los subtítulos de cada trozo en tiempos relativos."""
    if len(trozos) == 1:
        a, b = trozos[0]
        return montar(entrada, a, b - a, titulo, subtitulos_de(a, b), salida, registro, marca=marca,
                      palabras=palabras_de(a, b) if palabras_de else None, titulo_s=titulo_s, recorte=recorte)
    salida = os.path.abspath(salida)
    carpeta = os.path.dirname(salida)
    base = os.path.splitext(os.path.basename(salida))[0]
    partes = []
    try:
        lista = hls.cargar(entrada)
        for k, (a, b) in enumerate(trozos):
            parte = os.path.join(carpeta, f"{base}.parte{k}.mp4")
            montar(lista, a, b - a, titulo, subtitulos_de(a, b), parte, registro, marca=marca,
                   palabras=palabras_de(a, b) if palabras_de else None,
                   titulo_s=titulo_s if k == 0 or not titulo_s else 0.001,   # (luego, ya sin título)
                   recorte=recorte)
            partes.append(parte)
        # Se vuelven a codificar al pegar, con los tiempos de cada trozo puestos a cero: con «-c copy»
        # los trozos de Twitch arrastran su tiempo de origen y el vídeo pegado sale con huecos.
        entradas, filtro = [], ""
        for k, x in enumerate(partes):
            entradas += ["-i", x]
            filtro += f"[{k}:v]setpts=PTS-STARTPTS[v{k}];[{k}:a]asetpts=PTS-STARTPTS[a{k}];"
        filtro += "".join(f"[v{k}][a{k}]" for k in range(len(partes))) + f"concat=n={len(partes)}:v=1:a=1[v][a]"
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *entradas,
                            "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", salida],
                           capture_output=True, text=True, timeout=1200, env=red.entorno_minimo())
        if p.returncode or not os.path.exists(salida):
            raise FalloMontaje("no se pudieron pegar los trozos: " + red.sin_urls((p.stderr or "").strip()[-200:] or "sin detalle"))
        esperado = sum(y - x for x, y in trozos)
        real = duracion_video(salida)
        if not real or abs(real - esperado) > 2:
            raise FalloMontaje(f"el vídeo pegado dura {real or 0:.1f} s y debería durar {esperado:.1f} s")
        registro(f"[montaje] {os.path.basename(salida)}: {len(trozos)} trozos pegados "
                 f"({real or 0:.1f} s, {os.path.getsize(salida) / 1e6:.1f} MB)")
        return salida
    except hls.FalloHLS as e:
        raise FalloMontaje(red.sin_urls(e)[:200])
    finally:
        for x in partes:
            try:
                os.remove(x)
            except OSError:
                pass


# --- Filtro de desnudos (NudeNet, gratis y local) ----------------------------------------

EXPUESTO = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "FEMALE_BREAST_EXPOSED",
            "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"}
TAPADO = {"FEMALE_BREAST_COVERED", "BUTTOCKS_COVERED", "FEMALE_GENITALIA_COVERED"}


def _recortes_juego(ruta, carpeta, n):
    """La imagen del juego entera y tres cuadrados (izquierda, centro, derecha): NudeNet mira a
    320 px, y con el cuadro entero una persona sale diminuta."""
    import cv2  # noqa: WPS433 (solo hace falta aquí)
    img = cv2.imread(ruta)
    if img is None:
        raise FalloMontaje(f"no se pudo leer {os.path.basename(ruta)}")
    alto, ancho = img.shape[:2]
    trozos = [img] + [img[:, x:x + alto] for x in (0, (ancho - alto) // 2, ancho - alto)]
    rutas = []
    for k, t in enumerate(trozos):
        r = os.path.join(carpeta, f"t{n:04d}_{k}.jpg")
        cv2.imwrite(r, t, [cv2.IMWRITE_JPEG_QUALITY, 92])
        rutas.append(r)
    return rutas


_DETECTOR = []


def _detector(clase):
    """NudeNet cargado una sola vez por trabajo (antes, el modelo se leía del disco en cada Short)."""
    if not _DETECTOR:
        _DETECTOR.append(clase())
    return _DETECTOR[0]


def revisar_desnudos(video, cada=0.5, umbral=0.5, umbral_fuerte=0.75, umbral_tapado=0.75,
                     fraccion_tapado=0.3, registro=print, recorte=0.0):
    """(True, detalle) si se puede publicar; (False, motivo) si no; (None, motivo) si no se pudo
    comprobar (sin NudeNet o cualquier fallo): en ese caso no se publica.

    Mira solo la zona del juego del Short (1080×608), dos veces por segundo, entera y en tres
    cuadrados para que NudeNet vea a las personas con más detalle. Se descarta con una detección
    clara (≥ umbral_fuerte) o con detecciones en dos fotogramas o más: un aviso suelto y flojo en
    un solo fotograma suele ser un falso positivo con los gráficos de un juego."""
    try:
        from nudenet import NudeDetector  # noqa: WPS433 (opcional: solo en GitHub Actions)
    except Exception as e:  # ImportError u otro fallo al cargar el modelo
        return None, f"sin filtro de desnudos ({type(e).__name__})"
    tmp = tempfile.mkdtemp(prefix="nude_")
    nombres = ("entero", "izquierda", "centro", "derecha")
    try:
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", video,
                            "-vf", f"fps={1 / cada:g},crop={ANCHO}:{juego(recorte)[0]}:0:{juego(recorte)[1]}", "-q:v", "2",
                            os.path.join(tmp, "f%04d.jpg")], capture_output=True, timeout=600, env=red.entorno_minimo())
        fotos = sorted(glob.glob(os.path.join(tmp, "f*.jpg")))
        if p.returncode or not fotos:
            return None, "no se pudieron sacar fotogramas para el filtro"
        detector = _detector(NudeDetector)
        tapados, expuestos = 0, []
        for n, ruta in enumerate(fotos):
            tapado = False
            for k, r in enumerate(_recortes_juego(ruta, tmp, n)):
                for d in detector.detect(r) or []:
                    clase, score = str(d.get("class") or d.get("label") or ""), float(d.get("score") or 0)
                    if clase in EXPUESTO and score >= umbral:
                        expuestos.append((score, n * cada, clase.lower(), nombres[k]))
                    elif clase in TAPADO and score >= umbral_tapado:
                        tapado = True
            tapados += tapado
        for score, seg, clase, zona in sorted(expuestos, reverse=True)[:5]:
            registro(f"[filtro]   {clase} {score:.2f} en el segundo {seg:.1f} ({zona})")
        segundos = sorted({seg for _, seg, _, _ in expuestos})
        if expuestos and (max(expuestos)[0] >= umbral_fuerte or len(segundos) >= 2):
            score, seg, clase, _ = max(expuestos)
            return False, (f"desnudo ({clase}, {score:.2f}) en el segundo {seg:.0f}"
                           f"{f'; aparece en {len(segundos)} fotogramas' if len(segundos) > 1 else ''}")
        if tapados >= max(3, fraccion_tapado * len(fotos)):
            return False, f"mucha piel a la vista ({tapados} de {len(fotos)} fotogramas)"
        extra = ""
        if expuestos:
            score, seg, clase, _ = max(expuestos)
            extra = f"; ignoro un aviso suelto ({clase} {score:.2f} en el segundo {seg:.1f})"
        return True, f"filtro de desnudos: ok ({len(fotos)} fotogramas{extra})"
    except Exception as e:  # cualquier fallo = sin comprobar = no se publica
        return None, f"el filtro de desnudos falló ({type(e).__name__}: {red.sin_urls(e)[:80]})"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
