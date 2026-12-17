"""Ajustes por juego: dónde está el minimapa (partida o cinemática), el menú de pausa
(capítulo y misión) y los subtítulos. Medidos sobre fotogramas reales de los directos.

Las coordenadas van en fracciones del fotograma (0-1), así valen para cualquier resolución.
Un juego sin perfil se analiza igual, pero sin saber si es partida o cinemática: en ese
caso la IA decide solo con los subtítulos, el volumen y el movimiento.
"""
import re
import unicodedata

PERFILES = {
    "gta6": {
        "nombres": ["grand theft auto vi", "gta vi", "gta 6"],
        "etiqueta": "GTA 6",
        "hashtags": ["#GTA6", "#GTAVI"],
        # Minimapa (abajo a la izquierda): rectángulo con borde claro. Medido en el GTA 6 #23.
        "minimapa": {"arriba": 0.8167, "abajo": 0.9722, "izq": 0.0156, "der": 0.1734, "umbral": 0.7},
        # Menú de pausa: fondo muy desenfocado; arriba a la derecha «CAPÍTULO 4» y la misión.
        "menu": {"nitidez_max": 6.0, "panel": [0.70, 0.07, 0.995, 0.24],
                 "patron": r"CAP[IÍ1l]TULO\s*(\d+)"},
        "subtitulos": [0.18, 0.80, 0.82, 0.975],
        # «HAS FALLADO»: pantalla teñida de rojo con letras blancas en el centro (misión fallida, p. ej.
        # cuando te mata el tigre). Medido en el GTA 6 #23: rojo 66-78 %, blanco 489-514 px (normal: <25 % y <100).
        "fallo": {"rojo_min": 0.45, "blanco_min": 150},
        # Rockstar retira los vídeos sueltos de cinemáticas y los spoilers.
        "solo_partida": True,
    },
}

DEFECTO = {
    "nombres": [],
    "etiqueta": "",
    "hashtags": [],
    "minimapa": None,
    "menu": None,
    "subtitulos": [0.15, 0.78, 0.85, 0.975],
    "solo_partida": False,
}


def _normal(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", t)).strip()


def para_juego(nombre, titulo=""):
    """(clave, perfil) del juego; ("", DEFECTO) si no hay uno propio.

    Primero por la categoría de Twitch y, si no casa (categoría puesta mal o sin poner), por el
    título del directo («GTA 6 Modo Historia #23»): así no se apaga el filtro de cinemáticas por
    un despiste al configurar el directo."""
    n = _normal(nombre)
    for clave, p in PERFILES.items():
        if any(n == _normal(x) for x in p["nombres"]):
            return clave, p
    t = f" {_normal(titulo)} "
    for clave, p in PERFILES.items():
        if any(f" {_normal(x)} " in t for x in p["nombres"]):
            return clave, p
    return "", DEFECTO


def etiqueta_juego(nombre, perfil):
    return perfil.get("etiqueta") or str(nombre or "").strip()


def hashtags(nombre, perfil):
    if perfil.get("hashtags"):
        return list(perfil["hashtags"])
    base = re.sub(r"[^A-Za-z0-9]", "", unicodedata.normalize("NFKD", str(nombre or ""))
                  .encode("ascii", "ignore").decode())
    return ["#" + base] if 2 < len(base) <= 30 else []
