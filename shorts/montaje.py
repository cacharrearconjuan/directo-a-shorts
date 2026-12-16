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


def ass(titulo, subtitulos, duracion, marca=MARCA):
    """Texto ASS con la marca, el título (todo el clip) y los subtítulos del juego."""
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ANCHO}
PlayResY: {ALTO}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Marca,DejaVu Sans,40,&H003C3CFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,2,0,1,3,0,8,60,60,250,1
Style: Titulo,DejaVu Sans,70,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,6,2,8,70,70,320,1
Style: Sub,DejaVu Sans,54,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,5,1,8,70,70,{Y_JUEGO + ALTO_JUEGO + 36},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    fin = _tiempo_ass(duracion)
    ev = [f"Dialogue: 0,{_tiempo_ass(0)},{fin},Marca,,0,0,0,,{marca}",
          f"Dialogue: 0,{_tiempo_ass(0)},{fin},Titulo,,0,0,0,,{escapar_ass(titulo)}"]
    for s in subtitulos:
        if s["t1"] - s["t0"] < 0.4:
            continue
        ev.append(f"Dialogue: 0,{_tiempo_ass(s['t0'])},{_tiempo_ass(min(duracion, s['t1']))},Sub,,0,0,0,,"
                  f"{escapar_ass(s['texto'])}")
    return cab + "\n".join(ev) + "\n"


def comando(entrada, inicio, duracion, ruta_ass, salida):
    filtro = (f"[0:v]scale={ANCHO}:{ALTO}:force_original_aspect_ratio=increase,crop={ANCHO}:{ALTO},"
              f"scale=270:480,boxblur=6:2,scale={ANCHO}:{ALTO},eq=brightness=-0.12[fondo];"
              f"[0:v]scale={ANCHO}:{ALTO_JUEGO}[juego];"
              f"[fondo][juego]overlay=0:{Y_JUEGO},ass=filename={ruta_ass},setsar=1[v];"
              f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{inicio:.2f}", "-i", entrada, "-t", f"{duracion:.2f}",
            "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", salida]


def montar(entrada, inicio, duracion, titulo, subtitulos, salida, registro=print, intentos=3):
    """Monta el Short leyendo solo ese trozo de la emisión. Reintenta si se corta la red."""
    carpeta = os.path.dirname(os.path.abspath(salida))
    os.makedirs(carpeta, exist_ok=True)
    ruta_ass = os.path.join(carpeta, os.path.splitext(os.path.basename(salida))[0] + ".ass")
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write(ass(titulo, subtitulos, duracion))
    ultimo = ""
    for i in range(intentos):
        t0 = time.time()
        p = subprocess.run(comando(entrada, inicio, duracion, ruta_ass, salida), capture_output=True,
                           text=True, timeout=1800)
        if p.returncode == 0 and os.path.exists(salida) and os.path.getsize(salida) > 100_000:
            registro(f"[montaje] {os.path.basename(salida)} en {int(time.time() - t0)} s "
                     f"({os.path.getsize(salida) / 1e6:.1f} MB)")
            return salida
        ultimo = (p.stderr or "").strip().splitlines()[-1:] or ["sin detalle"]
        ultimo = ultimo[0][:200]
        registro(f"[montaje] intento {i + 1} falló: {ultimo}")
        time.sleep(10 * (i + 1))
    raise FalloMontaje(ultimo)


# --- Filtro de desnudos (NudeNet, gratis y local) ----------------------------------------

EXPUESTO = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "FEMALE_BREAST_EXPOSED",
            "BUTTOCKS_EXPOSED", "ANUS_EXPOSED"}
TAPADO = {"FEMALE_BREAST_COVERED", "BUTTOCKS_COVERED", "FEMALE_GENITALIA_COVERED"}


def revisar_desnudos(video, cada=1.0, umbral=0.45, umbral_tapado=0.75, fraccion_tapado=0.3):
    """(True, detalle) si se puede publicar; (False, motivo) si no; (None, motivo) si no se pudo
    comprobar (sin NudeNet): en ese caso no se publica."""
    try:
        from nudenet import NudeDetector  # noqa: WPS433 (opcional: solo en GitHub Actions)
    except Exception as e:  # ImportError u otro fallo al cargar el modelo
        return None, f"sin filtro de desnudos ({type(e).__name__})"
    tmp = tempfile.mkdtemp(prefix="nude_")
    try:
        p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", video,
                            "-vf", f"fps=1/{cada},scale=640:-2", os.path.join(tmp, "f%04d.jpg")],
                           capture_output=True, timeout=600)
        fotos = sorted(glob.glob(os.path.join(tmp, "*.jpg")))
        if p.returncode or not fotos:
            return None, "no se pudieron sacar fotogramas para el filtro"
        detector = NudeDetector()
        tapados = 0
        for ruta in fotos:
            dets = detector.detect(ruta) or []
            for d in dets:
                clase, score = str(d.get("class") or d.get("label") or ""), float(d.get("score") or 0)
                if clase in EXPUESTO and score >= umbral:
                    return False, f"desnudo ({clase.lower()}, {score:.2f}) en el segundo {fotos.index(ruta) * cada:.0f}"
            if any(str(d.get("class") or d.get("label") or "") in TAPADO and float(d.get("score") or 0) >= umbral_tapado
                   for d in dets):
                tapados += 1
        if tapados >= max(3, fraccion_tapado * len(fotos)):
            return False, f"mucha piel a la vista ({tapados} de {len(fotos)} fotogramas)"
        return True, f"filtro de desnudos: ok ({len(fotos)} fotogramas)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
