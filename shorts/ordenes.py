"""Ideas de Shorts por Telegram y lo que Juan decide con ellas.

Al acabar un directo, la IA (super-ia o Groq) elige hasta 7 momentos, los mira con visión y los
manda al canal de avisos como ideas numeradas. Juan contesta en el canal (el bot es administrador
y lee lo que se publica allí):

  /subir 1 hoy 19:00, 3 sábado 19:00, 5 ya     monta, revisa y sube o programa (hora de Madrid)
  /no 2 4 motivo                               descarta; el motivo se apunta para aprender
  /titulo 3 Nuevo título                       cambia el título antes de subir
  /forzar 3                                    sube aunque el filtro de desnudos haya avisado
  /cola                                        qué está programado y cuándo sale
  /cancelar 3                                  quita de la cola una idea que aún no se ha subido
  /personaje Halifax: el jefe del muelle        enseña un nombre para los títulos
  /ideas                                       vuelve a mandar la lista
  /directo 20                                  saca ideas del directo #20 (de Twitch o, si ya lo borró, de YouTube)
  /clip 24 2:11:30 2:14:10                     monta justo ese trozo del directo #24 y te lo manda antes de subirlo
  /tiktok 171 · /tiktok todos                  manda el vídeo y el texto para TikTok de un Short 🔧 ya programado
  /ayuda

Lo que acepta y lo que descarta queda en estado.json («gustos») y se le pasa a la IA en los
directos siguientes. Solo se atienden mensajes del chat de TELEGRAM_CHAT_ID y, en un grupo, solo los de
sus administradores.
"""
import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import estado as est
from . import red, youtube

MADRID = ZoneInfo("Europe/Madrid")
DIAS = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4, "sabado": 5, "domingo": 6}
AYUDA = ("Órdenes (escríbelas aquí):\n"
         "/subir 1 hoy 19:00, 3 sábado 19:00, 5 ya — monta, revisa y sube o programa (hora de España)\n"
         "   Números 1-100: Directo con Juan · del 101 en adelante 🔧: Cacharrear con Juan\n"
         "   Sin hora, a las 19:00. Si ese día hay un vídeo a menos de 2 h, el Short va 2 h antes del vídeo\n"
         "/no 2 4 motivo — descarta; el motivo me sirve para aprender lo que te gusta\n"
         "   Motivos cortos: r relleno · c se corta · n no se entiende · co conducción · rep repetida · "
         "p no pasa nada\n"
         "👍 y 👎 debajo de cada vídeo: con 👎 la descarto y aprendo el motivo; con 👍 solo apunto que te gusta (no la subo). "
         "Tardan hasta 10 minutos en marcarse\n"
         "/titulo 3 Nuevo título — cambia el título antes de subir\n"
         "/subir 4 sábado 19:00 título: Persigo a Halifax — con el título corregido\n"
         "/subir 12 hoy 23:40 forzar — sin las 2 horas de margen que piden las de más de 1 minuto (si la música tiene "
         "derechos, YouTube puede bloquearla ya publicada)\n"
         "/forzar 3 — súbela aunque el filtro de desnudos haya avisado (después de verla)\n"
         "/cola — qué está programado y cuándo sale\n"
         "/calendario — Shorts día a día (los dos canales) y qué días faltan\n"
         "/cancelar 3 — quita de la cola una idea que aún no se ha subido\n"
         "/personaje Halifax: jefe del muelle — enseña un nombre para que salga en los títulos\n"
         "/ideas — vuelve a mandar la lista\n"
         "/directo 20 — saca 5 ideas del directo que lleva «#20» en el título\n"
         "/directo último · /directo 13/12 · /directo <enlace de YouTube> — el último directo, el de ese día o "
         "ese directo\n"
         "   (Twitch borra los directos a los 7 días: los más viejos los saco de YouTube)\n"
         "/clip 24 2:11:30 2:14:10 — el trozo que tú digas del directo #24: te mando el vídeo con su título y lo subes con "
         "/subir\n"
         "   Con varios trozos: /clip 24 2:11:30 2:12:15 2:16:20 2:17:15 · Con tu título: … título: Rescato a Rafa\n"
         "   Sin número de directo, el último. Como mucho, 3 minutos en total\n"
         "/clip <enlace> 16:35 17:15 título: Activa tu usuario — lo mismo de un vídeo de Cacharrear con Juan 🔧 (con el "
         "título puesto todo el Short). Si quieres, al final: descripción: …\n"
         "/video <enlace> (o /cacharrea <enlace>) — 5 ideas de un vídeo de Cacharrear con Juan 🔧 · "
         "/video último — el último que subiste\n"
         "   En Oculto también vale. Orden: /idiomas → /video → /subir (con fecha) → y al final prográmalo en Studio\n"
         "   (privado o programado no puedo bajarlo: las ideas esperan a que salga)\n"
         "/idiomas <enlace> [fr,hi] [titulos] — lanza cacharrear-idiomas (vale en Oculto; si ya está programado o "
         "privado, solo con «titulos»: títulos y descripciones)\n"
         "/tiktok 171 · /tiktok todos — el vídeo y el texto para TikTok de un Short 🔧 ya programado "
         "(los nuevos te llegan solos al programarlos)")


def _sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


# /no 102 r → «relleno»: el motivo enseña al juez lo que no gusta, y escribirlo entero cuesta
MOTIVOS_CORTOS = {"r": "relleno", "c": "se corta antes de acabar", "n": "no se entiende sin el vídeo",
                  "co": "es solo conducción", "rep": "repetida", "p": "no pasa nada"}


# Botones debajo de cada vídeo de muestra (Juan, 2-ene): hasta entonces, decir que no era escribir «/no N motivo», y 79 de
# 114 ideas se quedaron sin contestar. Cada canal, con sus tres motivos más corrientes
VOTOS = {"directo": ("c", "p", "co"), "principal": ("c", "n", "r")}
ROTULOS = {"c": "👎 Se corta", "p": "👎 No pasa nada", "co": "👎 Solo conduce", "n": "👎 No se entiende", "r": "👎 Relleno"}
_VOTO = re.compile(r"(si|no)(?::([a-z]{1,3}))?")
_CLAVE_VOD = re.compile(r"[A-Za-z0-9_:-]{1,40}")


def teclado(clave, n, voto=""):
    """Los botones de la idea `n` del vídeo `clave`, con ✅ en lo que Juan haya votado. Llevan la clave del vídeo porque los
    números de las ideas se repiten de un directo a otro. Telegram admite 64 letras por botón."""
    def boton(rotulo, v):
        return {"text": ("✅ " if v == voto else "") + rotulo, "callback_data": f"v|{clave}|{n}|{v}"}
    return {"inline_keyboard": [[boton("👍 Me gusta", "si"), boton("👎 No", "no")],
                                [boton(ROTULOS[m], f"no:{m}") for m in VOTOS[canal_de(clave)]]]}


def orden_de_boton(q, chat):
    """El botón que ha pulsado alguien en el chat, como una orden más («/voto clave n voto mensaje aviso»), o None."""
    msg = q.get("message") or {}
    partes = str(q.get("data") or "").split("|")
    if str((msg.get("chat") or {}).get("id")) != chat or len(partes) != 4 or partes[0] != "v":
        return None
    _, clave, n, voto = partes
    if not (_CLAVE_VOD.fullmatch(clave) and n.isdigit() and _VOTO.fullmatch(voto)):
        return None
    return f"/voto {clave} {n} {voto} {int(msg.get('message_id') or 0)} {re.sub(r'[^0-9]', '', str(q.get('id') or '')) or 0}"


def hms(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def enlace_twitch(vod_id, t):
    t = max(0, int(t))
    if str(vod_id).startswith("yt_h:"):
        return "(vídeo oculto)"
    yid = youtube.id_directo(vod_id)
    if yid or str(vod_id).startswith("yt:"):         # directo que solo está en YouTube, o vídeo largo 🔧
        return f"https://youtu.be/{yid or str(vod_id)[3:]}?t={t}"
    return f"https://www.twitch.tv/videos/{vod_id}?t={t // 3600}h{t % 3600 // 60:02d}m{t % 60:02d}s"


def enlace(vod_id, t, v=None):
    """Enlace al momento t de un directo: al de YouTube si se sabe el desfase (no caduca), si no al de
    Twitch (que lo borra a los 7 días)."""
    if v and v.get("yt_tramos") and not str(vod_id).startswith(("yt:", "yt_h:")):
        vid, ty = youtube.enlace_en_directo([tuple(x) for x in v["yt_tramos"]], t)
        if vid and ty is not None:
            return f"https://youtu.be/{vid}?t={max(0, int(ty))}"
    return enlace_twitch(vod_id, t)


# --- Fechas -----------------------------------------------------------------------------

class FechaMal(ValueError):
    pass


MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
         "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
         "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "sept": 9,
         "oct": 10, "nov": 11, "dic": 12}


_MESES_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
                 "octubre", "noviembre", "diciembre"]
_DIAS_LARGOS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
# Palabras que pueden ir en una fecha; cualquier otra se pregunta en vez de adivinar
_VOCABULARIO = set(_MESES_LARGOS + _DIAS_LARGOS + [
    "hoy", "manana", "pasado", "tarde", "noche", "madrugada", "mediodia", "a", "las", "la", "el", "lo", "de", "del",
    "por", "en", "sobre", "hacia", "eso", "esto", "este", "esta", "proximo", "proxima", "que", "viene", "punto", "dia",
    "h", "hs", "hrs", "hr", "horas", "hora", "pm", "am", "ya", "ahora", "mismo", "momento", "al", "y", "e", "media",
    "cuarto", "semana", "mes", "setiembre", "ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "sept",
    "oct", "nov", "dic", "miércoles", "sábado", "mañana", "mediodía", "día", "próximo", "próxima"])


def corregir_fecha(texto):
    """Corrige meses y días de la semana mal escritos («Diembre», «Dicembre», «Sabdo») sin tocar el resto."""
    import difflib

    def cambio(m):
        palabra = m.group(0)
        p = _sin_tildes(palabra).lower()
        if len(p) < 5 or p in _VOCABULARIO:
            return palabra
        parecida = difflib.get_close_matches(p, _MESES_LARGOS + _DIAS_LARGOS, n=1, cutoff=0.75)
        return parecida[0] if parecida else palabra
    return re.sub(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]+", cambio, texto)


_HORA = re.compile(r"\b\d{1,2}[:.h]\d{2}(?!\d)|\b\d{1,2}\s*(?:h|horas?)\b|\ba\s+las?\s+\d{1,2}\b")


def _bonito_dia(d):
    return d.replace("miercoles", "miércoles").replace("sabado", "sábado")


def leer_cuando(texto, ahora=None, hora_defecto=(19, 0)):
    """«hoy 19:00», «mañana», «sábado 19h», «20/12 21:30», «el 20 a las 19:00», «2 de enero 19:00»,
    «sábado a las 7 de la tarde», «ya» → ISO en UTC, o None = ahora mismo. Hora de España."""
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(MADRID)
    t = _sin_tildes(texto or "").strip()
    if not t or re.fullmatch(r"(ya|ahora|ahora mismo|al momento)", t):
        return None
    # 1) La fecha (y se quita del texto para que sus números no se tomen por la hora)
    dia, resto = None, t
    m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", resto)
    m_mes = re.search(r"\b(\d{1,2})\s+(?:de\s+)?(" + "|".join(sorted(MESES, key=len, reverse=True)) + r")\b\.?", resto)
    sem = "|".join(DIAS)
    no_hora = r"(?!\s*(?:[:.h]\d|h\b|horas?\b|/))"
    # «26 sábado», «el 26», «el sábado 26», «sábado día 26»: el número es el día del mes
    m_dia = (re.search(r"\b(\d{1,2})\s+(?:de\s+)?(" + sem + r")\b", resto)
             or re.search(r"\b(?:el|dia)\s+(?:(" + sem + r")\s+)?(?:dia\s+)?(\d{1,2})\b" + no_hora, resto)
             or re.search(r"\b(" + sem + r")\s+dia\s+(\d{1,2})\b" + no_hora, resto))
    if not m_dia:
        # «sábado 26 19:00»: también es el día… pero solo si la hora va aparte («sábado 19» es a las 19:00)
        m_sem = re.search(r"\b(" + sem + r")\s+(\d{1,2})\b" + no_hora, resto)
        if m_sem and _HORA.search(resto[:m_sem.start()] + " " + resto[m_sem.end():]):
            m_dia = m_sem
    try:
        if m:
            anio = int(m.group(3)) if m.group(3) else None
            anio = anio + 2000 if anio is not None and anio < 100 else anio
            dia = datetime(anio or ahora.year, int(m.group(2)), int(m.group(1))).date()
            if not anio and dia < ahora.date() - timedelta(days=1):     # «2/1» escrito en diciembre: enero
                dia = dia.replace(year=dia.year + 1)
            resto = resto[:m.start()] + " " + resto[m.end():]
        elif m_mes:
            dia = datetime(ahora.year, MESES[m_mes.group(2)], int(m_mes.group(1))).date()
            if dia < ahora.date() - timedelta(days=1):
                dia = dia.replace(year=dia.year + 1)
            resto = resto[:m_mes.start()] + " " + resto[m_mes.end():]
        elif m_dia:
            grupos = [g for g in m_dia.groups() if g]
            n = int(next(g for g in grupos if g.isdigit()))
            dicho = next((g for g in grupos if not g.isdigit()), None)
            dia = datetime(ahora.year, ahora.month, n).date() if n >= ahora.day else None
            if dia is None:                                          # «el 3» escrito el 28: el mes que viene
                mes, anio = (1, ahora.year + 1) if ahora.month == 12 else (ahora.month + 1, ahora.year)
                dia = datetime(anio, mes, n).date()
            if dicho and DIAS[dicho] != dia.weekday():           # «lunes 29» y el 29 es martes: mejor preguntar
                real = next(d for d, k in DIAS.items() if k == dia.weekday())
                raise FechaMal(f"el {n} es {_bonito_dia(real)}, no {_bonito_dia(dicho)}")
            resto = resto[:m_dia.start()] + " " + resto[m_dia.end():]
    except FechaMal:
        raise
    except ValueError:
        raise FechaMal(f"fecha no válida: {texto!r}")
    raras = [w for w in re.findall(r"[a-zñ]+", resto) if w not in _VOCABULARIO]
    if raras:
        raise FechaMal(f"no entiendo «{raras[0]}» en la fecha (ejemplos: sábado 19:00, 27/12 17:00, "
                       "27 de diciembre a las 17:00)")
    # 2) La hora: «19:00», «19h», «19.30», «a las 7», «7 de la tarde», «7 y media»
    h, mi = hora_defecto
    hora = (re.search(r"\b(\d{1,2})[:.h](\d{2})(?!\d)", resto) or re.search(r"\b(\d{1,2})\s*(?:h|horas?)\b", resto)
            or re.search(r"\ba\s+las?\s+(\d{1,2})\b", resto) or re.search(r"\b(\d{1,2})\b", resto))
    if hora:
        h = int(hora.group(1))
        mi = int(hora.group(2)) if hora.lastindex and hora.lastindex >= 2 and hora.group(2) else 0
        if re.search(r"\bde\s+la\s+(?:tarde|noche)\b|\bpor\s+la\s+(?:tarde|noche)\b|\bpm\b", resto) and h < 12:
            h += 12
        if hora.lastindex == 1 and re.search(r"\b" + str(hora.group(1)) + r"\s+y\s+media\b", resto):
            mi = 30
        elif hora.lastindex == 1 and re.search(r"\b" + str(hora.group(1)) + r"\s+y\s+cuarto\b", resto):
            mi = 15
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            raise FechaMal(f"hora no válida: {texto!r}")
    # 3) El día si no venía escrito: «pasado mañana», «mañana» (no «por la mañana»), día de la semana, «hoy»
    if dia is None:
        dia = ahora.date()
        sin_franja = re.sub(r"\b(?:por|de|esta)\s+la\s+manana\b|\besta\s+manana\b", " ", resto)
        if "pasado manana" in sin_franja:
            dia = dia + timedelta(days=1 if ahora.hour < 6 else 2)   # de madrugada, como «mañana»
        elif re.search(r"\bmanana\b", sin_franja):
            # De madrugada (antes de las 6 en España), «mañana» es el día que empieza al levantarse: hoy
            dia = dia + timedelta(days=0 if ahora.hour < 6 else 1)
        else:
            for nombre, num in DIAS.items():
                if re.search(r"\b" + nombre + r"\b", resto):
                    dias = (num - ahora.weekday()) % 7
                    dia = dia + timedelta(days=dias)
                    if dias == 0 and (h, mi) <= (ahora.hour, ahora.minute):
                        dia = dia + timedelta(days=7)
                    break
    cuando = datetime(dia.year, dia.month, dia.day, h, mi, tzinfo=MADRID)
    if cuando <= ahora + timedelta(minutes=20):
        raise FechaMal(f"«{texto.strip()}» ya ha pasado o está demasiado cerca (pon «ya» para subirla ahora)")
    return est.iso(cuando)


def bonito(iso):
    if not iso:
        return "ahora"
    d = est.fecha(iso).astimezone(MADRID)
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"{dias[d.weekday()]} {d.day}/{d.month} a las {d.hour}:{d.minute:02d}"


# --- Órdenes ------------------------------------------------------------------------------

_MES = (r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|"
        r"ene|feb|mar|abr|may|jun|jul|ago|sept?|oct|nov|dic")
# Un número es de idea si NO es parte de la fecha: ni hora («19:00», «19h», «19.30»), ni día del mes
# («28/12», «28 diciembre», «28 de diciembre»)
_NUM_IDEA = (r"(?<!\d)\d+(?!\d)(?!\s*(?:[:.h/]\s*\d|h\b|horas?\b|(?:de\s+)?(?:" + _MES + r")\b\.?))")


def numeros(texto):
    """«1 3, 5 y 7» → [1, 3, 5, 7] (solo los números que van al principio y no son de la fecha:
    en «192 28 diciembre 19:00» la idea es la 192 y el 28 es el día)."""
    m = re.match(r"\s*((?:" + _NUM_IDEA + r"\s*(?:,|y\b|e\b)?\s*)+)", texto, re.I)
    return ([int(x) for x in re.findall(r"\d+", m.group(1))], texto[m.end():].strip()) if m else ([], texto.strip())


_RELLENO = re.compile(r"^(?:[\s:.,;\-–—=»«\"']+|(?:es|ser[ií]a|seria|deber[ií]a\s+ser|tendr[ií]a\s+que\s+ser|tiene\s+que\s+ser|"
                      r"correcto|incorrecto|mal|malo|nuevo|bueno|que\s+sea|pon(?:le|lo)?)\b)", re.I)


def limpiar_titulo(t):
    """«incorrecto. Coche volcado, robó bolsa» → «Coche volcado, robó bolsa»."""
    t = (t or "").strip()
    while True:
        m = _RELLENO.match(t)
        if not m or not m.group(0):
            break
        t = t[m.end():]
    t = t.strip().strip("«»\"'").strip()
    return (t[:1].upper() + t[1:])[:95]


_FORZAR = re.compile(r"\b(?:forzar|forzad[ao]|fu[eé]rzal[ao]|(?:a\s+la\s+)?fuerza)\b", re.I)


def con_forzar(texto):
    """¿«/subir 12 hoy 23:40 forzar»? (solo antes de «título»: «título: A la fuerza» no cuenta)"""
    return bool(_FORZAR.search(re.split(r"\bt[ií]tulo\b", texto or "", maxsplit=1, flags=re.I)[0]))


CLIP_MIN, CLIP_MAX = 8, 180                         # (YouTube admite Shorts de hasta 3 minutos)
DESCRIPCION_MAX = 3000                              # (YouTube admite 5000; detrás va el enlace al vídeo completo)
_TIEMPO = re.compile(r"(?<![\d:/])(?:(\d{1,2}):)?(\d{1,3}):(\d{2})(?![\d:])")
EJEMPLO_CLIP = "ejemplo: /clip 24 2:11:30 2:14:10 (horas:minutos:segundos, el minuto que ves en YouTube)"


def leer_clip(resto):
    """«24 2:11:30 2:14:10 título: X» → {"directo": "24", "trozos": [[7890, 8050]], "titulo": "X"}. Con más de dos
    tiempos, de dos en dos: varios trozos pegados en el mismo Short. Lo que vaya tras «descripción:» (lo último, puede
    llevar varias líneas) es el texto del Short en YouTube."""
    descripcion, m_d = "", re.search(r"\bdescripci[oó]n\s*:", resto, re.I)
    if m_d:
        descripcion, resto = resto[m_d.end():].strip()[:DESCRIPCION_MAX], resto[:m_d.start()]
    titulo, m_t = "", re.search(r"\bt[ií]tulo\b", resto, re.I)
    if m_t:
        titulo, resto = limpiar_titulo(resto[m_t.end():]), resto[:m_t.start()]
        if not titulo:
            raise FechaMal(f"falta el título tras «título:» ({EJEMPLO_CLIP} título: Rescato a Rafa)")
    hallados = list(_TIEMPO.finditer(resto))
    if len(hallados) < 2 or len(hallados) % 2:
        raise FechaMal(f"/clip necesita dónde empieza y dónde acaba ({EJEMPLO_CLIP})")
    ts = [int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) for m in hallados]
    if any(int(m.group(3)) > 59 or (m.group(1) and int(m.group(2)) > 59) for m in hallados):
        raise FechaMal(f"ese tiempo no existe: los minutos y los segundos llegan a 59 ({EJEMPLO_CLIP})")
    trozos = [[float(a), float(b)] for a, b in zip(ts[::2], ts[1::2])]
    for a, b in trozos:
        if b <= a:
            raise FechaMal(f"el trozo acaba ({hms(b)}) antes de empezar ({hms(a)}); {EJEMPLO_CLIP}")
    total = sum(b - a for a, b in trozos)
    if total < CLIP_MIN:
        raise FechaMal(f"de {hms(trozos[0][0])} a {hms(trozos[-1][1])} son {total:.0f} segundos. ¿Son horas y minutos? "
                       f"Escríbelo con los segundos: {EJEMPLO_CLIP}")
    if total > CLIP_MAX:
        raise FechaMal(f"eso dura {total:.0f} segundos y un Short no puede pasar de {CLIP_MAX} (3 minutos). Quita "
                       f"{total - CLIP_MAX:.0f} o elige solo lo mejor en varios trozos: "
                       "/clip 24 2:11:30 2:12:15 2:16:20 2:17:15")
    de = resto[:hallados[0].start()]
    # (en un enlace no se toca el final: el id de un vídeo puede acabar en «-»)
    datos = {"directo": de.strip() if "youtu" in de.lower() else de.strip(" \t\n,;:-–"), "trozos": trozos, "titulo": titulo}
    return dict(datos, descripcion=descripcion) if descripcion else datos


def interpretar(texto):
    """Texto del mensaje → (orden, datos) o None si no es una orden."""
    t = (texto or "").strip()
    m = re.match(r"/(\w+)(?:@\w+)?\s*(.*)", t, re.S)
    if not m:
        return None
    orden, resto = _sin_tildes(m.group(1)), m.group(2).strip()
    if orden in ("sube", "subelo", "subela", "publica", "publicar", "programa", "programar"):
        orden = "subir"
    if orden == "subir":
        pedidos = []
        # «/subir 4 sábado 19:00 título: Persigo a Halifax» (o «titulo incorrecto. …», «título sería …»)
        titulo = ""
        # «… igual» / «aunque coincida»: sube aunque a esa hora ya salga otro Short
        # (solo antes de «título»: «título: Me da igual» no cuenta)
        m_t = re.search(r"\bt[ií]tulo\b", resto, re.I)
        cola_titulo = ""
        if m_t:
            resto, cola_titulo = resto[:m_t.start()], resto[m_t.end():]
        _igual = r"\b(?:igual|aun\s*as[ií]|aún\s*así|aunque\s+coincida)\b"
        igual = bool(re.search(_igual, resto, re.I))
        resto = _FORZAR.sub(" ", re.sub(_igual, " ", resto, flags=re.I))      # («forzar» lo mira con_forzar)
        if m_t:
            titulo = limpiar_titulo(cola_titulo)
            if not titulo:
                raise FechaMal("falta el título (ejemplo: /subir 4 sábado 19:00 título: Persigo a Halifax)")
        resto = corregir_fecha(resto)                # «27 Diembre» → «27 diciembre»
        # También «/subir 3 4 domingo 19:00 y lunes 19:00»: varias fechas en el mismo orden que los números
        trozos, sueltos = [], []
        for x in [x for x in re.split(r"[,;\n]", resto) if x.strip()]:
            nums, cuando = numeros(x)
            if nums and not cuando.strip():         # «1, 2 y 3 domingo 19:00»: el 1 va con la fecha de después
                sueltos += nums
                continue
            nums, sueltos = sueltos + nums, []
            # «domingo 19:00 y 4 lunes 20:00», también «… y 4 hoy 20:00» y «… y 4 27/12 20:00» (antes, «hoy» y las
            # fechas con barra no partían y daba «1 idea y 2 fechas»; auditoría del 20-dic). La «h» suelta sigue
            # fuera para no partir «7 y 30 h»
            partes = re.split(r"\s+y\s+(?=\d+\s+(?:hoy\b|\d{1,2}/\d{1,2}\b|[^\d\s:./h]))", cuando, flags=re.I)
            trozos.append(" ".join(map(str, nums)) + " " + partes[0])
            trozos += partes[1:]
        if sueltos:                                 # sin fecha: luego se le pregunta cuándo
            trozos.append(" ".join(map(str, sueltos)))
        for trozo in [t for t in trozos if t.strip()]:
            nums, cuando = numeros(trozo)
            if not nums:
                raise FechaMal(f"no entiendo «{trozo.strip()}» (ejemplo: /subir 1 hoy 19:00, 3 sábado 19:00)")
            fechas = [x.strip() for x in re.split(r"\s+(?:y|e)\s+(?!media\b|cuarto\b)", cuando) if x.strip()]
            if len(nums) > 1 and len(fechas) == len(nums):
                pedidos += [([n], f) for n, f in zip(nums, fechas)]
            elif len(fechas) > 1:
                raise FechaMal(f"en «{trozo.strip()}» hay {len(nums)} ideas y {len(fechas)} fechas "
                               "(ejemplo: /subir 3 domingo 19:00, 4 lunes 19:00)")
            else:
                pedidos.append((nums, cuando))
        if not pedidos:
            raise FechaMal("falta qué idea subir (ejemplo: /subir 1 hoy 19:00)")
        if titulo and sum(len(n) for n, _ in pedidos) != 1:
            raise FechaMal("el título solo vale si subes una idea (ejemplo: /subir 4 sábado 19:00 título: …)")
        return "subir", (pedidos, titulo, igual)
    if orden in ("clip", "clips", "corte", "cortar"):
        return "clip", leer_clip(resto)
    if orden in ("no", "descartar", "fuera"):
        nums, motivo = numeros(resto)
        return "no", (nums, MOTIVOS_CORTOS.get(_sin_tildes(motivo).strip(), motivo))
    if orden == "titulo":
        nums, titulo = numeros(resto)
        if len(nums) != 1 or not titulo:
            raise FechaMal("ejemplo: /titulo 3 La osa se lanza a por los ecologistas 🐻")
        return "titulo", (nums[0], titulo[:95])
    if orden == "forzar":
        return "forzar", numeros(resto)[0]
    if orden in ("ideas", "lista"):
        return "ideas", None
    if orden == "directo" and re.search(r"youtu\.?be|youtube\.com", resto, re.I):
        # Un directo de Directo con Juan en YouTube; si el enlace es de otro vídeo, pasa a /video (🔧)
        return "directo", resto.strip()[:200]
    if orden in ("cacharrea", "cacharrear", "cacharreo", "principal", "canal"):
        return "video", resto.strip() or "último"
    if orden in ("cola", "programados", "agenda"):
        return "cola", None
    if orden in ("calendario", "dias", "huecos"):
        m_d = re.search(r"\d+", resto)
        return "calendario", max(3, min(31, int(m_d.group()))) if m_d else 14
    if orden == "tiktok":
        nums = numeros(resto)[0]
        return "tiktok", nums or "todos"
    if orden in ("cancelar", "quitar"):
        nums = numeros(resto)[0]
        if not nums:
            raise FechaMal("ejemplo: /cancelar 3")
        return "cancelar", nums
    if orden in ("personaje", "personajes", "glosario"):
        nombre, _, que = re.sub(r"\s+[-–—]\s+", ": ", resto, count=1).partition(":")
        nombre = nombre.strip().strip("«»\"'")
        if not nombre:
            return "personajes", None
        if len(nombre) > 40:
            raise FechaMal("ejemplo: /personaje Halifax: jefe del muelle")
        return "personaje", (nombre, que.strip()[:120])
    if orden in ("video", "largo"):
        return "video", (resto.strip()[:200] or "último")
    if orden == "voto":                             # (no se escribe: sale de los botones, orden_de_boton)
        m = re.fullmatch(r"(\S+) (\d{1,6}) (\S+) (\d+) (\d+)", resto)
        if not m or not _CLAVE_VOD.fullmatch(m.group(1)) or not _VOTO.fullmatch(m.group(3)):
            return None
        return "voto", {"clave": m.group(1), "n": int(m.group(2)), "voto": m.group(3), "mensaje": int(m.group(4)),
                        "aviso": m.group(5)}
    if orden in ("idiomas", "traducir", "doblaje"):
        return _parsear_idiomas(resto)
    if orden == "directo":
        if not resto:
            raise FechaMal("ejemplo: /directo 20 · /directo último · /directo 13/12")
        return "directo", resto.strip()[:40]
    if orden in ("ayuda", "help", "start"):
        return "ayuda", None
    return None


_RE_IDIOMA = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,4})*$")


def _parsear_idiomas(resto):
    """Parsea «<url_o_id> [idiomas] [titulos]» tolerando espacios tras comas de teclado móvil."""
    partes = (resto or "").split()
    if not partes:
        return "idiomas_mal", None
    primero = partes[0].strip()
    yt_id = id_de_enlace(primero) or (primero if youtube.es_id(primero) else None)
    if not yt_id:
        return "idiomas_mal", None
    idiomas, solo_titulos = [], False
    for raw in partes[1:]:
        for trozo in raw.split(","):
            tok = trozo.strip()
            if not tok:
                continue
            if _sin_tildes(tok) in ("titulos", "solo_titulos"):
                solo_titulos = True
            elif _RE_IDIOMA.fullmatch(tok):
                if tok not in idiomas:
                    idiomas.append(tok)
            else:
                return "idiomas_mal", None
    return "idiomas", (yt_id, ",".join(idiomas), solo_titulos)


# --- Telegram -----------------------------------------------------------------------------

def token_ordenes():
    """Bot propio para las órdenes. NO se usa TELEGRAM_TOKEN para leer: es @yt_video_alerts_bot, el
    de moderación de la comunidad, que está siempre leyendo (getUpdates) desde Render; si otro
    programa leyera con el mismo token, se quitarían los mensajes el uno al otro."""
    return os.environ.get("TELEGRAM_ORDENES_TOKEN", "").strip()


def _api(metodo, datos=None, timeout=30, token=None):
    token = token or token_ordenes()               # (solo el bot de órdenes: el de moderación no se toca)
    return red.pedir(f"https://api.telegram.org/bot{token}/{metodo}", datos=datos or {}, metodo="POST",
                     timeout=timeout)


def mandar(texto, html=False, copiar=None):
    """Manda un mensaje al chat. Con html=True, el texto va en HTML (p. ej. un <pre> que se copia de un toque).
    `copiar` = (rótulo, texto): un botón debajo que deja ese texto copiado. Si Telegram no lo acepta, va sin botón."""
    if not (token_ordenes() and os.environ.get("TELEGRAM_CHAT_ID")):
        print("[telegram] sin TELEGRAM_ORDENES_TOKEN o sin TELEGRAM_CHAT_ID; no se manda el mensaje")
        return False
    ok = True
    for i in range(0, len(texto), 3900):                     # Telegram corta en 4096
        for intento in range(3):                             # cortes de red sueltos (ConnectionReset…)
            datos = {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texto[i:i + 3900],
                     "disable_web_page_preview": True}
            if html:
                datos["parse_mode"] = "HTML"
            if copiar and i + 3900 >= len(texto):            # (en el último trozo; Telegram admite hasta 256 letras)
                datos["reply_markup"] = {"inline_keyboard": [[{"text": copiar[0], "copy_text": {"text": copiar[1][:256]}}]]}
            r = _api("sendMessage", datos)
            if r.status == 400 and datos.pop("reply_markup", None):
                print(f"[telegram] sin el botón de copiar ({red.sin_urls(r.texto[:150])})")
                r = _api("sendMessage", datos)
            if r.ok or (r.status and r.status < 500 and r.status != 429):
                break
            import time
            time.sleep(3 * (intento + 1))
        if not r.ok:
            print(f"[telegram] no se pudo mandar ({r.error or r.status}: {red.sin_urls(r.texto[:150])})")
            ok = False
    return ok


def aviso_fallo(tipo, registro=None):
    """Aviso a Telegram cuando falla el trabajo de un directo («directo») o de un vídeo largo («largo»). Si lo que
    falló fue instalar ffmpeg en la máquina de GitHub (INSTALAR=failure), lo dice: no es culpa del vídeo."""
    vod = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("VOD", ""))[:40]
    if tipo == "largo":
        que, pedir = (f"de https://youtu.be/{vod}" if vod else "del vídeo"), "/video y el enlace"
    else:
        que, pedir = "del directo que pediste", "/directo"
    if os.environ.get("INSTALAR") == "failure":
        texto = (f"⚠️ 🔧 No pude sacar las ideas {que}: GitHub no pudo instalar ffmpeg en su máquina (fallo suyo, "
                 f"no del vídeo). Vuelve a pedirlo con {pedir} en un rato.")
    elif tipo == "largo":
        texto = f"⚠️ 🔧 No pude sacar las ideas {que} (fallo inesperado). Vuelve a pedirlo con {pedir} en un rato."
    else:
        texto = f"⚠️ No pude sacar las ideas {que}. Vuelve a pedirlo con {pedir} en un rato."
    (registro or mandar)(texto)
    return texto


def mandar_video(ruta, texto, ligero=True, botones=None):
    """Manda el Short al chat: por defecto una versión ligera (para verlo en el móvil antes de decidir); con
    ligero=False, el archivo tal cual (para subirlo a TikTok; tiene que caber en los 50 MB de los bots).
    `botones`: el teclado() que va debajo. Si Telegram no lo acepta, el vídeo llega sin botones."""
    import shutil
    import subprocess
    import tempfile
    chat, token = os.environ.get("TELEGRAM_CHAT_ID", ""), token_ordenes()
    if not (chat and token and os.path.exists(ruta)):
        return False
    carpeta = tempfile.mkdtemp(prefix="tg_") if ligero else ""   # (sin carpeta si va el archivo tal cual)
    previa = os.path.join(carpeta, "previa.mp4") if ligero else ""
    envio = previa if ligero else ruta
    try:
        if ligero:
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", ruta, "-vf", "scale=540:-2",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "96k",
                            "-movflags", "+faststart", previa], capture_output=True, timeout=600, check=True,
                           env=red.entorno_minimo())
        # (la URL lleva el token: va por la entrada estándar con --config, no en los argumentos del proceso)
        for teclas in ([["--form-string", "reply_markup=" + json.dumps(botones)], []] if botones else [[]]):
            p = subprocess.run(["curl", "-sS", "-m", "600", "-o", "/dev/null", "-w", "%{http_code}", "--config", "-",
                                "--form-string", f"chat_id={chat}", "--form-string", f"caption={texto[:1000]}",
                                "--form-string", "supports_streaming=true", *teclas,
                                "-F", f"video=@{envio};type=video/mp4"],
                               input=f'url = "https://api.telegram.org/bot{token}/sendVideo"\n',
                               capture_output=True, text=True, timeout=630, env=red.entorno_minimo())
            if p.stdout.strip() != "400" or not teclas:
                break
            print("[telegram] el vídeo no se aceptó con los botones; va sin ellos")
        ok = p.stdout.strip() == "200"
        if not ok:
            print(f"[telegram] el vídeo no se pudo mandar (HTTP {p.stdout.strip() or '?'})")
        return ok
    except (OSError, subprocess.SubprocessError) as ex:
        print(f"[telegram] el vídeo no se pudo preparar ({type(ex).__name__})")
        return False
    finally:
        if carpeta:
            shutil.rmtree(carpeta, ignore_errors=True)


def _administradores(chat):
    """Ids de los administradores del chat. Si Telegram no los da, RuntimeError: esta ronda no se lee nada
    (ni avanza el offset) y se reintenta en la siguiente. Antes se aceptaban las órdenes de cualquiera del
    grupo mientras Telegram fallaba (lo vio Gemini el 19-dic)."""
    r = _api("getChatAdministrators", {"chat_id": chat}, token=token_ordenes())
    try:
        j = r.json() if r.ok else {}
    except ValueError:
        j = {}
    if not j.get("ok"):
        raise RuntimeError(f"no pude comprobar los administradores del grupo ({r.status}); lo leo en la siguiente ronda")
    # (sin «None»: un mensaje sin remitente no debe coincidir con una entrada sin id)
    return {str(uid) for m in j.get("result") or [] if (uid := (m.get("user") or {}).get("id")) is not None}


def mensajes_nuevos(offset):
    """(mensajes del chat configurado, offset siguiente). Solo texto que empieza por «/», y los botones de las ideas
    (como «/voto …»). En un grupo, solo los de sus administradores (o los que un administrador manda en nombre del
    grupo); en un canal solo pueden escribir los administradores, pero los botones los puede pulsar cualquiera que lo
    lea: esos, siempre comprobados."""
    if not token_ordenes():
        raise RuntimeError("falta TELEGRAM_ORDENES_TOKEN (un bot propio para las órdenes)")
    r = _api("getUpdates", {"offset": offset, "timeout": 0,
                            "allowed_updates": ["channel_post", "message", "callback_query"]}, token=token_ordenes())
    try:
        j = r.json() if r.ok else {}
    except ValueError:
        j = {}
    if not j.get("ok"):
        raise RuntimeError(f"getUpdates falló ({r.status}: {red.sin_urls(r.texto[:200])})")
    chat = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    out, siguiente, admins, ajenos = [], offset, "sin leer", 0
    for u in j.get("result") or []:
        siguiente = max(siguiente, int(u["update_id"]) + 1)
        if u.get("callback_query"):
            q = u["callback_query"]
            boton, quien = orden_de_boton(q, chat), q.get("from") or {}
            if boton and not quien.get("is_bot"):
                if admins == "sin leer":
                    admins = _administradores(chat)
                if str(quien.get("id")) in admins:
                    out.append(boton)
            continue
        msg = u.get("channel_post") or u.get("message") or {}
        otro = str((msg.get("chat") or {}).get("id"))
        if otro != chat:
            # Para cambiar de canal: «/vincular» en el canal nuevo (con el bot de administrador) y el bot
            # contesta allí mismo con su id, sin dejarlo en los registros públicos.
            # Solo con HABILITAR_VINCULAR=1 (si no, el bot no contesta nada a chats ajenos)
            if (os.environ.get("HABILITAR_VINCULAR") == "1"
                    and (msg.get("text") or "").strip().lower().startswith("/vincular")
                    and (msg.get("chat") or {}).get("type") in ("group", "supergroup", "channel")):
                _api("sendMessage", {"chat_id": otro, "text": f"El id de este canal es {otro}\nPonlo en el secreto "
                                     "TELEGRAM_CHAT_ID de directo-a-shorts y los Shorts pasarán a llegar aquí."},
                     token=token_ordenes())
            continue
        texto = msg.get("text") or ""
        if not texto.startswith("/"):
            continue
        if u.get("message"):
            anonimo = str((msg.get("sender_chat") or {}).get("id")) == chat
            if not anonimo:
                # Bots normales no pueden dar órdenes; admins anónimos (GroupAnonymousBot) sí.
                if (msg.get("from") or {}).get("is_bot"):
                    continue
                if admins == "sin leer":
                    admins = _administradores(chat)
                if str((msg.get("from") or {}).get("id")) not in admins:
                    ajenos += 1
                    continue
        out.append(texto)
    if ajenos:
        print(f"[ordenes] {ajenos} orden(es) de quien no es administrador del grupo: no se atienden")
        _api("sendMessage", {"chat_id": chat, "text": "⚠️ Solo los administradores del grupo pueden darme órdenes."},
             token=token_ordenes())
    return out, siguiente


def marcar_votos(votos):
    """El ✅ en el botón que pulsó Juan: así ve que ha llegado (el bot lee cada 10 minutos). Nunca frena nada."""
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    for x in votos:
        if x["aviso"] != "0":                       # (quita el relojito; pasado un rato Telegram ya no lo admite)
            _api("answerCallbackQuery", {"callback_query_id": x["aviso"], "text": x["texto"][:190]})
        r = _api("editMessageReplyMarkup", {"chat_id": chat, "message_id": x["mensaje"], "reply_markup": x["teclado"]})
        if not r.ok and "not modified" not in (r.texto or ""):
            print(f"[telegram] no pude marcar un botón ({r.status})")


# --- Ideas --------------------------------------------------------------------------------

MINUTO = 60                                         # a partir de aquí, una reclamación de Content ID bloquea el Short
MARGEN_LARGO_H = 2                                  # los de más de 1 minuto, con tiempo para ver si YouTube los bloquea


def duracion_idea(i):
    trozos = i.get("trozos") or ([[i["inicio"], i["fin"]]] if "inicio" in i and "fin" in i else [])
    return sum(b - a for a, b in trozos)


def es_de_mas_de_un_minuto(i):
    return duracion_idea(i) > MINUTO


def pide_margen(i):
    """¿Tiene que esperar para ver si YouTube la bloquea? Las de más de 1 minuto, si Juan no ha dicho «forzar»."""
    return es_de_mas_de_un_minuto(i) and not i.get("sin_margen")


def crear_ideas(momentos, maximo=7):
    ideas = []
    for i, m in enumerate(momentos[:maximo], 1):
        trozos = m.get("trozos") or [[m["inicio"], m["fin"]]]
        idea = {"n": i, "inicio": m["inicio"], "fin": m["fin"], "trozos": trozos, "titulo": m["titulo"],
                "gancho": m.get("gancho", ""), "tipo": m.get("tipo", ""), "vista": m.get("vista", ""),
                "accion": m.get("accion"), "estado": "propuesta"}
        if m.get("juez_nota") is not None:          # lo que vio el juez, para que Juan decida antes
            idea["nota_juez"] = m["juez_nota"]
            idea["que_pasa"] = str((m.get("juez") or {}).get("que_pasa") or "")[:200]
        for k in ("tiktok_gancho", "tiktok_comentario"):   # (el juez del canal principal los da en la misma llamada)
            if (m.get("juez") or {}).get(k):
                idea[k] = m["juez"][k]
        for k in ("floja", "relleno"):
            if m.get(k):
                idea[k] = True
        if (m.get("juez") or {}).get("tiene_final") is False:
            idea["sin_final"] = True
        ideas.append(idea)
    return ideas


def mensaje_ideas(vod_id, titulo_vod, ideas, v=None, resumen=""):
    lineas = [f"🎬 Ideas de Shorts — {titulo_vod}", ""]
    for i in ideas:
        dur = sum(b - a for a, b in i["trozos"])
        marca = {"propuesta": "", "en_cola": " ⏳", "subida": " ✅", "programada": " 📅",
                 "descartada": " ❌", "frenada": " ⚠️"}.get(i.get("estado"), "")
        extra = (f" · {len(i['trozos'])} trozos" if i.get("tipo") == "a_mano" else
                 f" · racha de {len(i['trozos'])} intentos") if len(i["trozos"]) > 1 else ""
        lineas.append(f"{i['n']}. {i['titulo']}{marca}")
        lineas.append(f"   {hms(i['inicio'])} · {dur:.0f} s{extra} · {enlace(vod_id, i['inicio'], v)}")
        if es_de_mas_de_un_minuto(i):
            lineas.append(f"   ⚠️ {dur:.0f} s: si suena música con derechos, YouTube puede bloquearlo")
        if i.get("nota_juez") is not None and i.get("que_pasa"):
            marca = " (relleno)" if i.get("relleno") else " (floja)" if i.get("floja") else ""
            marca += " (no se ve el final)" if i.get("sin_final") else ""
            lineas.append(f"   ⭐ {i['nota_juez']}/10{marca} · {i['que_pasa'][:200]}")
        elif i.get("vista") and not re.search(r"\b(?:let's|the user)\b", i["vista"], re.I):
            lineas.append(f"   👁 {i['vista'][:220]}")
        lineas.append("")
    if resumen:
        lineas += [resumen, ""]
    lineas.append("Contesta aquí, por ejemplo: /subir 1 hoy 19:00, 3 sábado 19:00 · /no 2 motivo · /ayuda")
    if canal_de(vod_id) == "directo":
        lineas.append("✂️ ¿Falta un momento bueno? Dime el minuto y lo monto: /clip 2:11:30 2:14:10")
    return "\n".join(lineas)


def texto_gustos(e, maximo=12, canal="directo"):
    """Lo aprendido de Juan, para el prompt de la IA (cada canal lo suyo: lo de GTA no sirve para los
    tutoriales ni al revés)."""
    g = (e.get("gustos_principal") if canal == "principal" else e.get("gustos")) or {}
    partes = []
    if g.get("si"):
        partes.append("Ejemplos de Shorts que Juan SÍ ha elegido: " + "; ".join(f"«{x}»" for x in g["si"][-maximo:])
                      + (". Ya están publicados: otro tiroteo parecido no le interesa; los choques y vuelcos sí, aunque ya haya" if canal == "directo"
                         else ""))
    if g.get("no"):
        partes.append("Ideas que Juan ha DESCARTADO y por qué (no propongas nada parecido): "
                      + "; ".join(g["no"][-maximo:]))
    r = (e.get("rendimiento") or {}).get(canal) or {}
    if int(r.get("medidos") or 0) >= 6:             # con pocos datos, no se saca nada
        def lista(xs):
            return "; ".join(f"«{x['titulo']}» ({x['visitas']} visitas)" for x in xs)
        partes.append("Shorts del bot que MEJOR han funcionado en visitas reales (de 1 semana a mes y medio): "
                      + lista(r.get("mejores") or []))
        if r.get("peores"):
            partes.append("Y los que PEOR han funcionado: " + lista(r["peores"]))
    fallos = texto_fallos_del_juez(e, canal)
    return "\n".join(partes + ([fallos] if fallos else []))


def _apuntar(e, clave, texto, canal="directo"):
    g = e.setdefault("gustos_principal" if canal == "principal" else "gustos", {"si": [], "no": []})
    texto = texto[:200]
    g[clave] = [x for x in g.get(clave) or [] if x != texto][-39:] + [texto]   # (con 👍 y luego /subir, una sola vez)


def _gusto(e, clave, texto, idea):
    """Apunta en los gustos lo que Juan decide de una idea. Las de un vídeo en Oculto se guardan con la idea (cifrada)
    y pasan a los gustos cuando el vídeo sea público."""
    vod = next((k for k, v in (e.get("vods") or {}).items() if any(x is idea for x in v.get("ideas") or [])), "")
    if vod.startswith("yt_h:"):
        idea.setdefault("gustos_pendientes", []).append([clave, texto])
    else:
        _apuntar(e, clave, texto, canal_de(vod))


def _olvidar_gusto(e, idea, vod):
    """Quita de los gustos lo que se apuntó de esta idea con un botón (Juan ha cambiado de opinión)."""
    titulo = idea.get("titulo") or ""

    def suyo(x):
        return x == titulo[:200] or x.startswith(f"«{titulo}»"[:200])
    if vod.startswith("yt_h:"):
        idea["gustos_pendientes"] = [g for g in idea.get("gustos_pendientes") or [] if not suyo(g[1])]
        return
    g = e.get("gustos_principal" if canal_de(vod) == "principal" else "gustos") or {}
    for k in ("si", "no"):
        if g.get(k):
            g[k] = [x for x in g[k] if not suyo(x)]


def votar(e, d, respuestas):
    """👍 o 👎 (con su motivo) de Juan en una idea. 👎 la descarta, como /no; 👍 solo apunta que le gusta, no la sube. Se
    puede cambiar de opinión pulsando otro. Lo que ya está en YouTube no se toca: solo se aprende."""
    clave, n, voto = d["clave"], d["n"], d["voto"]
    vods = e.get("vods") or {}
    if clave not in vods and canal_de(clave) == "principal":
        # Se mandó con el vídeo en Oculto y ya es público: su entrada tiene otra clave, pero el número es solo suyo
        clave = next((k for k, v in vods.items() if canal_de(k) == "principal" and any(
            x.get("n") == n for x in v.get("ideas") or [])), clave)
    i = next((x for x in (vods.get(clave) or {}).get("ideas") or [] if x.get("n") == n), None)
    if i is None:
        respuestas.append(f"ℹ️ La idea {n} de ese botón es muy antigua y ya no la guardo.")
        return
    si, motivo = voto == "si", MOTIVOS_CORTOS.get((_VOTO.fullmatch(voto).group(2) or ""), "")
    if i.get("voto") != voto:
        _olvidar_gusto(e, i, clave)                 # (también el «sí» de haberla subido: manda lo último que dice)
        publicada = i.get("estado") in ("subida", "programada")
        if si and i.get("estado") == "descartada":
            i["estado"] = "frenada" if i.get("frenada_por") else "propuesta"   # (el filtro no se salta con un 👍)
            i.pop("motivo", None)
        elif not si and not publicada:
            i["estado"], i["motivo"] = "descartada", motivo
        i["voto"] = voto
        _gusto(e, "si" if si else "no", i["titulo"] if si else f"«{i['titulo']}»" + (f" — {motivo}" if motivo else ""), i)
    e.setdefault("_votos", []).append({
        "mensaje": d["mensaje"], "aviso": d["aviso"], "teclado": teclado(clave, n, voto),
        "texto": f"👍 Apuntado. Para subirla: /subir {n} y la hora" if si else "👎 Apuntado" + (f": {motivo}" if motivo else "")})


def texto_fallos_del_juez(e, canal="directo", maximo=4):
    """Las veces que la nota del juez y Juan no coincidieron, para que no repita el error: el 2-ene, las ideas que Juan
    elegía tenían de media un 6,2 y las que dejaba sin contestar, un 6,6. Nada de vídeos en Oculto."""
    gusto, disgusto = [], []
    for k, v in sorted((e.get("vods") or {}).items(), key=lambda kv: kv[1].get("actualizado") or ""):
        if canal_de(k) != canal or str(k).startswith("yt_h:") or v.get("oculto"):
            continue
        for i in v.get("ideas") or []:
            nota, estado = i.get("nota_juez"), i.get("estado")
            if nota is None:
                continue
            que = f"«{i.get('titulo')}»" + (f" ({i['que_pasa'][:110]})" if i.get("que_pasa") else "")
            if nota <= 6 and not str(i.get("voto") or "").startswith("no") and (
                    i.get("voto") == "si" or estado in ("subida", "programada", "en_cola")):
                gusto.append(f"{que}: un {nota}")
            elif nota >= 7 and (estado == "descartada" or str(i.get("voto") or "").startswith("no")):
                disgusto.append(f"{que}: un {nota}" + (f"; {i['motivo']}" if i.get("motivo") else ""))
    out = []
    if gusto:
        out.append("Notas que pusiste DEMASIADO BAJAS (a Juan le gustaron; sube las que se parezcan): " + " / ".join(gusto[-maximo:]))
    if disgusto:
        out.append("Notas que pusiste DEMASIADO ALTAS (Juan las descartó; baja las que se parezcan): " + " / ".join(disgusto[-maximo:]))
    return "\n".join(out)


def canal_de(clave):
    """«principal» (Cacharrear con Juan) para los vídeos largos «yt:…» / «yt_h:…»; «directo» para el resto."""
    return "principal" if str(clave or "").startswith(("yt:", "yt_h:")) else "directo"


def canal_de_idea(e, idea):
    for k, v in (e.get("vods") or {}).items():
        if any(x is idea for x in v.get("ideas") or []):
            return canal_de(k)
    return "directo"


MARGEN_VIDEO_MIN = 120          # entre un Short y un vídeo largo (o un estreno, o un directo): 2 horas
MARGEN_SHORT_MIN = 59           # entre dos Shorts: 1 hora


def es_video(p):
    """¿Es un vídeo largo (o estreno o directo programado) y no un Short? (los Shorts duran ≤ 3 min)."""
    seg = p.get("segundos")
    if p.get("directo"):
        return True
    if p.get("estreno") and not seg:                # directo programado: aún no tiene duración
        return True
    return bool(seg) and seg > 180


def _ocupadas(e, programados, excepto=None, canal=None, ahora=None):
    """[(fecha, título, es_vídeo, id)] de lo que ya sale en ese canal: ideas en cola o programadas, y lo
    programado en YouTube (Shorts, vídeos y estrenos)."""
    out = []
    en_youtube = {p.get("id") for p in programados or [] if p.get("id")}
    for vid, v in (e.get("vods") or {}).items():
        if canal and canal_de(vid) != canal:
            continue
        for i in v.get("ideas") or []:
            if i.get("youtube") in en_youtube:
                continue                            # cuenta con la hora que tiene en YouTube (Juan pudo moverla)
            if i is not excepto and i.get("publicar_en") and i.get("estado") in ("en_cola", "programada"):
                out.append((est.fecha(i["publicar_en"]), i["titulo"], False, i.get("youtube")))
    for p in programados or []:
        if canal and p.get("canal", "directo") != canal:
            continue
        if excepto and excepto.get("youtube") and p.get("id") == excepto.get("youtube"):
            continue
        cuando = p.get("publicar_en")
        if not cuando and p.get("privacidad") == "public" and p.get("publicado"):
            pub = est.fecha(p["publicado"])         # ya salió hoy: también cuenta (p. ej. un vídeo a las 18:00)
            if pub:                                 # YouTube apunta 18:00:20: sin quitarlo, las 20:00 quedan a menos de 2 h
                pub -= timedelta(minutes=pub.minute % 5, seconds=pub.second, microseconds=pub.microsecond)
            cuando = est.iso(pub) if pub and pub > (ahora or est.ahora()) - timedelta(hours=6) else None
        if cuando and (not excepto or p.get("titulo", "").split(" | ")[0] != excepto.get("titulo")):
            out.append((est.fecha(cuando), p.get("titulo", ""), es_video(p), p.get("id")))
    return [x for x in out if x[0]]


def sincronizar_horas(e, programados):
    """Si Juan cambia en Studio la hora de un Short que subió el bot, se apunta la nueva."""
    horas = {p["id"]: p.get("publicar_en") for p in programados or [] if p.get("id") and p.get("publicar_en")}
    cambios = 0
    for v in (e.get("vods") or {}).values():
        for i in v.get("ideas") or []:
            nueva = horas.get(i.get("youtube"))
            if nueva and i.get("estado") == "programada" and est.fecha(nueva) != est.fecha(i.get("publicar_en")):
                i["publicar_en"] = est.iso(est.fecha(nueva))
                cambios += 1
    return cambios


def choque_detalle(e, programados, cuando, excepto=None, canal=None, margen_short=None, margen_video=None, ahora=None):
    """Lo que sale en el mismo canal demasiado cerca de `cuando` (un Short nuevo): a menos de 2 h si es un
    vídeo largo o un estreno, a menos de 1 h si es otro Short. {titulo, video, cuando} o None."""
    c = est.fecha(cuando)
    ms = MARGEN_SHORT_MIN if margen_short is None else margen_short
    mv = MARGEN_VIDEO_MIN if margen_video is None else margen_video
    cerca = []
    for f, t, video, _ in _ocupadas(e, programados, excepto, canal, ahora):
        dist = abs((f - c).total_seconds())
        if dist < (mv if video else ms + 1) * 60:
            cerca.append((not video, dist, {"titulo": t, "video": video, "cuando": est.iso(f)}))
    return sorted(cerca, key=lambda x: (x[0], x[1]))[0][2] if cerca else None


def hora_short(e, programados, cuando, idea=None, canal="principal", ahora=None):
    """Regla de Juan: los Shorts, a las 19:00; si ese día hay un vídeo (o estreno) a menos de 2 horas, el
    Short va 2 horas ANTES del vídeo (vídeo a las 18:00 → Short a las 16:00), y si no cabe, 2 horas
    después. Devuelve (iso, vídeo que obligó a moverlo o None), o (None, motivo) si no hay hueco."""
    c = est.fecha(cuando)
    ahora = ahora or datetime.now(timezone.utc)
    cerca = choque_detalle(e, programados, cuando, excepto=idea, canal=canal, ahora=ahora)
    if not cerca or not cerca["video"]:
        return cuando, None
    videos = sorted(f for f, _, video, _ in _ocupadas(e, programados, idea, canal, ahora)
                    if video and abs((f - c).total_seconds()) < MARGEN_VIDEO_MIN * 60)
    for propuesta in (videos[0] - timedelta(minutes=MARGEN_VIDEO_MIN), videos[-1] + timedelta(minutes=MARGEN_VIDEO_MIN)):
        mismo_dia = propuesta.astimezone(MADRID).date() == c.astimezone(MADRID).date()
        if mismo_dia and propuesta > ahora + timedelta(minutes=20) and \
                not choque_detalle(e, programados, est.iso(propuesta), excepto=idea, canal=canal, ahora=ahora):
            return est.iso(propuesta), cerca
    return None, cerca


def choques_short_video(e, programados, horas=2, ahora=None):
    """Parejas (Short, vídeo) del mismo canal a menos de `horas` (para avisar aunque nadie use /subir:
    p. ej. si Juan programa un vídeo en Studio encima de un Short). [(canal, short, vídeo)]"""
    out = []
    for canal in NOMBRE_CANAL:
        cosas = _ocupadas(e, programados, canal=canal, ahora=ahora)
        shorts = [x for x in cosas if not x[2]]
        videos = [x for x in cosas if x[2]]
        for s_ in shorts:
            for v in videos:
                # (si el Short ya salió no se avisa: no se puede mover. El 27-dic pidió pasar a las 20:00 el de las 16:00)
                if abs((s_[0] - v[0]).total_seconds()) < horas * 3600 and s_[0] > (ahora or est.ahora()):
                    out.append((canal, s_, v))
    return out


def texto_cola(e, programados, ahora=None):
    filas = {}
    marca = {"principal": "🔧 ", "directo": ""}
    for p in programados or []:
        hace_1h = (ahora or datetime.now(timezone.utc)) - timedelta(hours=1)
        if p.get("publicar_en") and (est.fecha(p["publicar_en"]) or hace_1h) >= hace_1h:   # lo ya salido, fuera
            tipo = ("🎬 estreno: " if p.get("estreno") else "🎬 vídeo: ") if es_video(p) else ""
            filas[(p["publicar_en"], marca[p.get("canal", "directo")] + tipo + p["titulo"].split(" | ")[0])] = \
                f"https://youtu.be/{p['id']}"
    for k, v in (e.get("vods") or {}).items():
        for i in v.get("ideas") or []:
            if i.get("estado") == "en_cola":
                filas.setdefault((i.get("publicar_en") or "", marca[canal_de(k)] + i["titulo"]),
                                 "⏸ espera a que se publique el vídeo largo" if i.get("espera_publicacion")
                                 else f"⏸ YouTube limita la conexión de casa; lo pruebo el {bonito(i['reintentar_en'])}"
                                 if i.get("limitada_desde") and i.get("reintentar_en")
                                 else "⏳ montándose")
    if not filas:
        return "📭 No hay nada programado."
    lineas = ["📅 Programado en los dos canales (hora de España; 🔧 = Cacharrear con Juan, 🎬 = vídeo largo o estreno):"]
    for (cuando, titulo), extra in sorted(filas.items()):
        lineas.append(f"• {bonito(cuando) if cuando else 'ya'} — {titulo}\n   {extra}")
    if programados is None:
        lineas.append("(YouTube no ha contestado: solo veo lo que tengo apuntado)")
    return "\n".join(lineas)


NOMBRE_CANAL = {"principal": "🔧 Cacharrear con Juan", "directo": "Directo con Juan"}
_DIA_SEM = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def shorts_por_dia(e, programados, dias=14, ahora=None):
    """{canal: {fecha: [(hora, título, estado)]}} de hoy en adelante (hora de España): los Shorts que
    YouTube tiene publicados o programados (≤ 3 min y no directos) y los que están en cola montándose."""
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(MADRID)
    hoy = ahora.date()
    fechas = [hoy + timedelta(days=k) for k in range(dias)]
    out = {c: {f: [] for f in fechas} for c in NOMBRE_CANAL}
    vistos = set()
    for p in programados or []:
        if p.get("directo") or not p.get("segundos") or p["segundos"] > 180:
            continue
        if p.get("privacidad") == "public":
            cuando, estado = p.get("publicado"), "publicado"
        elif p.get("publicar_en"):
            cuando, estado = p["publicar_en"], "programado"
        else:
            continue                                # borrador privado u oculto: no sale
        c = est.fecha(cuando)
        if not c:
            continue
        c = c.astimezone(MADRID)
        canal = p.get("canal", "directo")
        if c.date() in out.get(canal, {}):
            out[canal][c.date()].append((c.strftime("%H:%M"), p.get("titulo", "").split(" | ")[0], estado))
            vistos.add(p.get("id"))
    for k, v in (e.get("vods") or {}).items():
        for i in v.get("ideas") or []:
            if i.get("estado") == "en_cola" and i.get("publicar_en") and i.get("youtube") not in vistos:
                c = est.fecha(i["publicar_en"]).astimezone(MADRID)
                if c.date() in out[canal_de(k)]:
                    out[canal_de(k)][c.date()].append((c.strftime("%H:%M"), i["titulo"], "en cola"))
    for canal in out:
        for f in out[canal]:
            out[canal][f].sort()
    return out


def videos_por_dia(programados, dias=14, ahora=None):
    """{canal: {fecha: [(hora, título)]}} de los vídeos largos y estrenos programados o publicados."""
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(MADRID)
    hoy = ahora.date()
    fechas = {hoy + timedelta(days=k) for k in range(dias)}
    out = {c: {} for c in NOMBRE_CANAL}
    for p in programados or []:
        if not es_video(p) or p.get("directo") and not p.get("estreno"):
            continue
        cuando = p.get("publicar_en") or (p.get("publicado") if p.get("privacidad") == "public" else None)
        c = est.fecha(cuando) if cuando else None
        if c and c.astimezone(MADRID).date() in fechas:
            c = c.astimezone(MADRID)
            out.setdefault(p.get("canal", "directo"), {}).setdefault(c.date(), []).append(
                (c.strftime("%H:%M"), p.get("titulo", "").split(" | ")[0]))
    return out


def texto_calendario(e, programados, dias=14, ahora=None):
    """¿Hay al menos un Short cada día en cada canal? Lista día a día, los huecos y qué ideas los llenarían."""
    tabla = shorts_por_dia(e, programados, dias, ahora)
    videos = videos_por_dia(programados, dias, ahora)
    lineas = [f"📅 Shorts por día, próximos {dias} días (hora de España; 🎬 = vídeo largo o estreno):"]
    for canal, por_dia in tabla.items():
        lineas.append(f"\n{NOMBRE_CANAL[canal]}:")
        huecos = []
        for f, lista in por_dia.items():
            dia = f"{_DIA_SEM[f.weekday()]} {f.day}/{f.month}"
            pelis = "".join(f" · 🎬 {h} {t[:30]}" for h, t in videos[canal].get(f, []))
            if lista:
                txt = "; ".join(f"{h} {t[:38]}" + (" (en cola)" if est_ == "en cola" else "") for h, t, est_ in lista[:2])
                lineas.append(f"• {dia}: {txt}" + (f" (+{len(lista) - 2})" if len(lista) > 2 else "") + pelis)
            else:
                lineas.append(f"• {dia}: ⚠️ ningún Short" + pelis)
                huecos.append(f)
        if huecos:
            libres = [i for k, v in (e.get("vods") or {}).items() if canal_de(k) == canal
                      for i in v.get("ideas") or [] if i.get("estado") == "propuesta"]
            if canal == "directo":
                libres = [i for i in libres if i in ((e.get("vods") or {}).get(e.get("ideas_vod")) or {}).get("ideas", [])]
            lineas.append(f"Faltan {len(huecos)} día(s)." + (
                " Ideas sin usar: " + ", ".join(str(i["n"]) for i in sorted(libres, key=lambda i: i["n"])[:12])
                if libres else " No me quedan ideas sin usar para este canal."))
            if libres:
                ejemplo = huecos[0]
                lineas.append(f"Ejemplo: /subir {sorted(libres, key=lambda i: i['n'])[0]['n']} "
                              f"{ejemplo.day}/{ejemplo.month} 19:00")
        else:
            lineas.append("✅ Todos los días tienen al menos uno.")
    choques = choques_short_video(e, programados, ahora=ahora)
    if choques:
        lineas.append("\n⚠️ Short y vídeo a menos de 2 horas (cambia la hora del Short):")
        for canal, s_, v in choques:
            lineas.append(f"• {NOMBRE_CANAL[canal]}: Short {bonito(est.iso(s_[0]))} «{s_[1][:40]}» ↔ vídeo "
                          f"{bonito(est.iso(v[0]))} «{v[1][:40]}»")
    if programados is None:
        lineas.append("\n(YouTube no ha contestado: solo veo lo que tengo en cola)")
    return "\n".join(lineas)


def mapa_ideas(e):
    """(n → idea, números repetidos). Números 1-100 (directos): manda el último directo con ideas
    (ideas_vod) y luego los demás por fecha. Números > 100 (canal principal, 🔧): cada uno es de un solo
    vídeo; si saliera en dos, es ambiguo y no se toca hasta que Juan lo aclare."""
    actual = e.get("ideas_vod")
    orden = sorted(((k, x) for k, x in (e.get("vods") or {}).items() if x.get("ideas")),
                   key=lambda kx: (kx[0] == actual, kx[1].get("actualizado") or ""), reverse=True)
    ideas, repetidos = {}, {}
    for k, x in orden:
        for i in x["ideas"]:
            n = i["n"]
            if n in ideas and n > 100 and ideas[n] is not i:
                repetidos.setdefault(n, [ideas[n]]).append(i)
            ideas.setdefault(n, i)
    return ideas, repetidos


def _ideas_pendientes(e, clave):
    v = (e.get("vods") or {}).get(clave) or {}
    return [i for i in v.get("ideas") or [] if i.get("estado") not in ("descartada",)]


def atender(e, textos, ahora=None, programados=None):
    """Aplica las órdenes al estado. Devuelve las respuestas para Telegram.
    `programados`: lo que YouTube tiene programado [{id, titulo, publicar_en}], si se pudo leer.
    Una orden que falla contesta con un aviso y no frena a las demás (ni deja el mensaje sin leer)."""
    respuestas = []
    ideas, repetidos = mapa_ideas(e)
    idiomas_vistos = set()
    for texto in textos:
        es_idiomas = bool(re.match(r"^/(?:idiomas|traducir|doblaje)(?:@\w+)?\b", (texto or "").strip(), re.I))
        try:
            _una_orden(e, texto, ideas, repetidos, respuestas, ahora, programados, idiomas_vistos)
        except FechaMal as ex:
            respuestas.append(f"⚠️ {ex}")
        except Exception as ex:                     # nunca se queda atascado en un mensaje
            print(f"[ordenes] fallo con una orden: {type(ex).__name__}"
                  + ("" if es_idiomas else f": {red.sin_urls(ex)}"))
            if es_idiomas:
                respuestas.append(f"⚠️ No he podido con /idiomas ({type(ex).__name__}). Uso: /idiomas <enlace> [fr,hi] [titulos]")
            else:
                respuestas.append(f"⚠️ No he podido con «{texto.strip()[:60]}» ({type(ex).__name__}). "
                                  "Revisa cómo está escrita o prueba otra vez; /ayuda tiene ejemplos.")
    return respuestas


def _una_orden(e, texto, ideas, repetidos, respuestas, ahora, programados, idiomas_vistos=None):
    r = interpretar(texto)
    if r is None:
        return
    orden, datos = r
    if orden == "ayuda":
        respuestas.append(AYUDA)
        return
    if orden == "idiomas_mal":
        respuestas.append("Uso: /idiomas <enlace> [fr,hi] [titulos]")
        return
    if orden == "idiomas":
        clave = tuple(datos)
        if idiomas_vistos is not None:
            if clave in idiomas_vistos:
                return
            idiomas_vistos.add(clave)
        e.setdefault("_pedidos_idiomas", []).append(clave)
        return
    if orden == "directo":
        e["pedido_directo"] = datos
        return
    if orden == "voto":
        votar(e, datos, respuestas)
        return
    if orden == "clip":                             # (sale del estado en el mismo paso: principal._pedido_clip)
        e.setdefault("_pedidos_clip", []).append(datos)
        return
    if orden == "video":
        e["pedido_video"] = datos
        respuestas.append("🔎 🔧 Busco ese vídeo en Cacharrear con Juan; te aviso en cuanto me ponga.")
        return
    if orden == "cola":
        respuestas.append(texto_cola(e, programados, ahora))
        return
    if orden == "calendario":
        respuestas.append(texto_calendario(e, programados, dias=datos, ahora=ahora))
        return
    if orden == "personajes":
        g = e.get("personajes") or {}
        respuestas.append("👥 Personajes que conozco: " + (", ".join(f"{k}" + (f" ({d})" if d else "") for k, d in g.items())
                                                          or "ninguno todavía") + "\nAñade: /personaje Halifax: jefe del muelle")
        return
    if orden == "personaje":
        nombre, que = datos
        e.setdefault("personajes", {})[nombre] = que
        respuestas.append(f"👤 Apuntado: {nombre}" + (f" — {que}" if que else "")
                          + ". Saldrá en los títulos cuando se le nombre en el tramo y cuadre con lo que se ve.")
        return
    if not ideas:
        respuestas.append("No hay ideas pendientes: llegarán cuando acabe el próximo directo.")
        return

    def idea(n):
        """La idea n, o None con el aviso ya puesto."""
        if n in repetidos:
            titulos = " / ".join(f"«{x['titulo'][:40]}»" for x in repetidos[n])
            respuestas.append(f"⚠️ El número {n} está repetido en dos vídeos ({titulos}). No lo toco: dímelo con "
                              "/ideas a la vista o pídeme que los renumere.")
            return None
        i = ideas.get(n)
        if not i:
            respuestas.append(f"⚠️ No hay idea {n}.")
        return i

    if orden == "ideas":
        antes = len(respuestas)
        vod_id = e.get("ideas_vod")
        v = (e.get("vods") or {}).get(vod_id) or {}
        if v.get("ideas"):
            respuestas.append(mensaje_ideas(vod_id, v.get("titulo", ""), _ideas_pendientes(e, vod_id), v))
        clave = e.get("ideas_vod_principal")
        vp = (e.get("vods") or {}).get(clave) or {}
        pend = [i for i in vp.get("ideas") or [] if i.get("estado") == "propuesta"]
        if pend:
            titulo_p = "Vídeo oculto" if str(clave or "").startswith("yt_h:") else (vp.get("titulo") or "Cacharrear con Juan")
            respuestas.append(mensaje_ideas(clave, "🔧 " + titulo_p, pend))
        otros = []
        for k, x in (e.get("vods") or {}).items():
            if k.startswith(("yt:", "yt_h:")) and k != clave:
                p = [i["n"] for i in x.get("ideas") or [] if i.get("estado") == "propuesta"]
                if p:
                    etiqueta = "Vídeo oculto" if k.startswith("yt_h:") else (x.get("titulo") or k)[:50]
                    otros.append(f"• «{etiqueta}»: {', '.join(map(str, p))}")
        if otros:
            respuestas.append("🔧 Más ideas sin usar del canal principal:\n" + "\n".join(otros))
        if len(respuestas) == antes:
            respuestas.append("No hay ideas pendientes.")
    elif orden == "subir":
        hechas, sin_margen, forzar = [], [], con_forzar(texto)
        datos, titulo_nuevo, igual = datos
        if titulo_nuevo:
            from .seleccion import palabras_prohibidas
            n = datos[0][0][0]
            if palabras_prohibidas(titulo_nuevo):
                respuestas.append(f"⚠️ «{palabras_prohibidas(titulo_nuevo)}» no puede ir en el título (YouTube lo castiga).")
                return
            i = idea(n)
            if i and i.get("estado") not in ("subida", "programada"):
                i["titulo"] = titulo_nuevo
                i.pop("sin_titulo", None)
                respuestas.append(f"✏️ Título de la {n}: «{titulo_nuevo}»")
        for nums, cuando_txt in datos:
            # «/subir 213 26 sábado 19:00»: el 26 no es una idea, es el día (va pegado al día de la semana)
            if (len(nums) > 1 and nums[-1] <= 31 and nums[-1] not in ideas
                    and re.match(r"\s*(?:" + "|".join(DIAS) + r")\b", _sin_tildes(cuando_txt))):
                nums, cuando_txt = nums[:-1], f"{nums[-1]} {cuando_txt}"
            if not cuando_txt.strip():
                # Sin fecha no se publica nada al momento por despiste: hay que decirlo («ya»)
                respuestas.append(f"⚠️ ¿Cuándo? Escribe por ejemplo /subir {nums[0]} sábado 19:00, o "
                                  f"/subir {nums[0]} ya para publicarla ahora mismo.")
                continue
            try:
                cuando = leer_cuando(cuando_txt, ahora)
            except FechaMal as ex:
                respuestas.append(f"⚠️ {', '.join(map(str, nums))}: {ex}")
                continue
            dudosos = [n for n in nums if n <= 31 and n not in ideas]
            if dudosos and len(dudosos) < len(nums):
                mes = (ahora or datetime.now(timezone.utc)).astimezone(MADRID).month
                otra = [n for n in nums if n not in dudosos][0]
                respuestas.append(f"⚠️ No sé si el {dudosos[0]} es una idea o el día, así que no subo nada de esta "
                                  f"orden. Escribe la fecha así: /subir {otra} {dudosos[0]}/{mes} 19:00")
                continue
            pedida = cuando
            for n in nums:
                cuando = pedida               # la de la orden, aunque a la anterior se le moviera
                i = idea(n)
                if not i:
                    continue
                if i.get("estado") in ("subida", "programada"):
                    respuestas.append(f"ℹ️ La {n} ya está subida: https://youtu.be/{i.get('youtube')}")
                    continue
                cerca = (choque_detalle(e, programados, cuando, excepto=i, canal=canal_de_idea(e, i), ahora=ahora)
                         if cuando else None)
                movida = ""
                if cerca and cerca["video"] and not igual:
                    nueva, _ = hora_short(e, programados, cuando, idea=i, canal=canal_de_idea(e, i), ahora=ahora)
                    if nueva:
                        movida = (f" — a las {est.fecha(cerca['cuando']).astimezone(MADRID):%H:%M} sale el vídeo "
                                  f"«{cerca['titulo'][:40]}», así que va 2 horas antes" if nueva < cuando else
                                  f" — a las {est.fecha(cerca['cuando']).astimezone(MADRID):%H:%M} sale el vídeo "
                                  f"«{cerca['titulo'][:40]}» y antes no cabe, así que va 2 horas después")
                        cuando, cerca = nueva, None
                ya_sale = cerca["titulo"] if cerca else None
                if cerca and not igual:
                    if cerca["video"]:
                        respuestas.append(f"⚠️ El {bonito(cerca['cuando'])} sale el vídeo «{cerca['titulo'][:60]}». Entre "
                                          f"un Short y un vídeo tiene que haber al menos 2 horas, así que no subo la "
                                          f"{n}: elige otra hora, o escribe /subir {n} {cuando_txt} igual")
                    else:
                        respuestas.append(f"⚠️ El {bonito(cerca['cuando'])} ya sale el Short «{cerca['titulo'][:60]}» "
                                          f"(a menos de 1 hora). No subo la {n}: elige otra hora, o escribe "
                                          f"/subir {n} {cuando_txt} igual")
                    continue
                if es_de_mas_de_un_minuto(i) and not forzar:       # (con «igual» no basta: hay que decir «forzar»)
                    minima = (ahora or est.ahora()) + timedelta(hours=MARGEN_LARGO_H)
                    if not cuando or est.fecha(cuando) < minima:
                        desde = minima + timedelta(minutes=14)      # (lo siguiente en punto de 5 min, con algo de aire)
                        desde -= timedelta(minutes=desde.minute % 5, seconds=desde.second, microseconds=desde.microsecond)
                        respuestas.append(f"⚠️ La {n} dura {duracion_idea(i):.0f} s. Si pasa de 1 minuto, tiene que salir "
                                          f"dentro de {MARGEN_LARGO_H} horas como poco, para ver antes si YouTube la "
                                          f"bloquea por la música. Por ejemplo: /subir {n} "
                                          f"{desde.astimezone(MADRID):%d/%m %H:%M}\n"
                                          f"Si te corre prisa y asumes el riesgo: /subir {n} {cuando_txt.strip()} forzar")
                        continue
                i.update(estado="en_cola", publicar_en=cuando)
                i.pop("sin_margen", None)
                if forzar and es_de_mas_de_un_minuto(i):
                    i["sin_margen"] = True
                    sin_margen.append(str(n))
                if i.get("previa") == "pedida":     # (un /clip pedido sin esperar a verlo: se monta ya para subirlo)
                    i["previa"] = "directa"
                for k in ("fallos", "reintentar_en", "error", "frenada_por", "espera_publicacion", "esperaba", "limitada_desde"):
                    i.pop(k, None)
                canal = " en Cacharrear con Juan 🔧" if canal_de_idea(e, i) == "principal" else ""
                hechas.append(f"{n} ({bonito(cuando)}{canal}{movida})" + (" — coincide con otro, como pediste" if ya_sale else ""))
        if hechas:
            respuestas.append("⏳ Monto y reviso: " + ", ".join(hechas) + ". Te aviso con el enlace."
                              + (f"\n⚠️ {', '.join(sin_margen)}: sin margen, como pediste. Si la música tiene derechos, YouTube "
                                 "puede bloquearla ya publicada; si me entero, te aviso." if sin_margen else ""))
    elif orden == "no":
        nums, motivo = datos
        hechas = []
        for n in nums:
            i = idea(n)
            if i and i.get("estado") not in ("subida", "programada"):
                i["estado"] = "descartada"
                i["motivo"] = motivo
                _gusto(e, "no", f"«{i['titulo']}»" + (f" — {motivo}" if motivo else ""), i)
                hechas.append(n)
        if hechas:
            respuestas.append(f"❌ Descartadas: {', '.join(map(str, hechas))}"
                              + (". Apuntado el motivo para la próxima." if motivo else "."))
    elif orden == "titulo":
        n, titulo = datos
        from .seleccion import palabras_prohibidas
        if palabras_prohibidas(titulo):
            respuestas.append(f"⚠️ «{palabras_prohibidas(titulo)}» no puede ir en el título (YouTube lo castiga).")
            return
        i = idea(n)
        if not i:
            return
        if i.get("estado") in ("subida", "programada"):
            respuestas.append(f"ℹ️ La {n} ya está en YouTube: el título se cambia en YouTube Studio "
                              f"(https://studio.youtube.com/video/{i.get('youtube')}/edit).")
        else:
            i["titulo"] = titulo
            i.pop("sin_titulo", None)
            respuestas.append(f"✏️ Título de la {n}: «{titulo}»")
    elif orden == "tiktok":
        respuestas.append(pedir_tiktok(e, datos, idea, ahora))
    elif orden == "cancelar":
        for n in datos:
            i = idea(n)
            if not i:
                continue
            if i.get("estado") in ("subida", "programada"):
                respuestas.append(f"ℹ️ La {n} «{i['titulo']}» ya está en YouTube; para quitarla bórrala en YouTube Studio: "
                                  f"https://studio.youtube.com/video/{i.get('youtube')}/edit")
            elif i.get("estado") in ("en_cola", "frenada"):
                i["estado"] = "propuesta"
                for k in ("publicar_en", "frenada_por", "reintentar_en", "espera_publicacion", "esperaba", "limitada_desde",
                          "sin_margen"):
                    i.pop(k, None)
                respuestas.append(f"↩️ La {n} «{i['titulo']}» sale de la cola; sigue en la lista por si la quieres luego.")
            else:
                respuestas.append(f"ℹ️ La {n} no estaba en la cola.")
    elif orden == "forzar":
        # Solo salta el filtro de desnudos. Una idea frenada en la vista previa no tiene hora: antes /forzar
        # la metía en la cola sin «publicar_en» y salía publicada al momento (lo vio Antigravity el 20-dic).
        # Las paradas por el título o por 3 fallos no son del filtro: se dice cómo seguir.
        from .seleccion import palabras_prohibidas
        for n in datos:
            i = idea(n)
            if not i:
                continue
            if i.get("estado") in ("subida", "programada", "descartada"):
                respuestas.append(f"ℹ️ La {n} ya está {i['estado']}: /forzar no le cambia nada.")
                continue
            if i.get("estado") != "frenada":
                i["revisado_a_mano"] = True
                respuestas.append(f"✅ La {n} queda marcada como revisada: si el filtro avisa, no la frena.")
                continue
            caducada = (i.get("publicar_en") and est.fecha(i["publicar_en"])
                        <= (ahora or est.ahora()) + (timedelta(hours=MARGEN_LARGO_H) if pide_margen(i)
                                                     else timedelta(minutes=20)))
            # Por qué se paró: /forzar solo salta el filtro de desnudos, y solo si fue él. Una idea parada por el
            # título nunca pasó el filtro: aunque luego se cambie el título, /forzar no la da por revisada
            # (auditoría del 20-dic). Las ideas de antes, sin «frenada_por»: solo si el filtro dejó su aviso
            motivo = i.get("frenada_por") or (
                "titulo" if palabras_prohibidas(i.get("titulo") or "") else
                "fallos" if (i.get("fallos") or 0) >= 3 else "filtro" if i.get("filtro") else "")
            if motivo == "titulo":
                que = palabras_prohibidas(i.get("titulo") or "")
                respuestas.append(f"⚠️ La {n} no está parada por el filtro sino por el título"
                                  + (f" («{que}»). Cámbialo con /titulo {n} Nuevo título y" if que else
                                     " (ya lo has cambiado). Para seguir,")
                                  + f" pídela con /subir {n} y la hora: pasará el filtro como cualquier otra.")
            elif motivo == "fallos":
                respuestas.append(f"⚠️ La {n} no está parada por el filtro sino porque falló 3 veces. "
                                  f"Pídela otra vez con /subir {n} y la hora.")
            elif motivo != "filtro":
                respuestas.append(f"⚠️ La {n} está parada, pero no por el filtro de desnudos. "
                                  f"Pídela otra vez con /subir {n} y la hora.")
            elif caducada:                          # su hora ya pasó: YouTube no acepta programar en pasado
                i.update(estado="propuesta", revisado_a_mano=True)
                i.pop("frenada_por", None)
                for k in ("publicar_en", "fallos", "reintentar_en", "error"):
                    i.pop(k, None)
                respuestas.append(f"✅ La {n} queda revisada, pero su hora ya pasó"
                                  + (" o está demasiado cerca (dura más de 1 minuto)" if pide_margen(i) else "")
                                  + f". Pídela otra vez con /subir {n} "
                                  f"y la hora nueva.")
            elif "publicar_en" in i:                # ya pedida con /subir («ya» guarda None: ahora mismo)
                i.update(estado="en_cola", revisado_a_mano=True)
                i.pop("frenada_por", None)
                for k in ("fallos", "reintentar_en", "error"):
                    i.pop(k, None)
                respuestas.append(f"⏳ La {n} va adelante aunque el filtro avisó"
                                  + (f" ({bonito(i['publicar_en'])})." if i.get("publicar_en") else "."))
            else:                                   # vista previa: aprobada, pero sin hora no se publica
                i.update(estado="propuesta", revisado_a_mano=True)
                i.pop("frenada_por", None)
                respuestas.append(f"✅ La {n} queda revisada: el filtro ya no la frena. Pídela cuando quieras "
                                  f"con /subir {n} y la hora (por ejemplo, /subir {n} sábado 19:00).")


def pedir_tiktok(e, datos, idea=None, ahora=None):
    """/tiktok N… o /tiktok todos: marca Shorts de Cacharrear con Juan ya subidos o programados para que el
    bot vuelva a montarlos y mande el vídeo y el texto para TikTok. Devuelve la respuesta."""
    ahora = ahora or est.ahora()
    if datos == "todos":
        elegidas = []
        for k, v in (e.get("vods") or {}).items():
            if not str(k).startswith(("yt:", "yt_h:")):
                continue
            for i in v.get("ideas") or []:
                sale = est.fecha(i.get("publicar_en"))
                if i.get("estado") == "programada" and sale and sale > ahora and i.get("tiktok") not in ("mandado", "pedido"):
                    elegidas.append(i)
        if not elegidas:
            return "🎵 No hay Shorts de Cacharrear con Juan programados que falten por mandar para TikTok."
        for i in elegidas:
            i.update(tiktok="pedido", tiktok_fallos=0)
            i.pop("tiktok_reintentar", None)
        nums = ", ".join(str(i["n"]) for i in sorted(elegidas, key=lambda i: i.get("publicar_en") or ""))
        return (f"🎵 Te preparo para TikTok {len(elegidas)} Short(s): {nums}. Te van llegando en las próximas vueltas, "
                "primero los que salen antes.")
    lineas = []
    for n in datos:
        i = idea(n) if idea else None
        if not i:
            continue
        if n <= 100:
            lineas.append(f"ℹ️ La {n} es de Directo con Juan: lo de TikTok es para los Shorts de Cacharrear con Juan 🔧.")
        elif i.get("estado") not in ("programada", "subida"):
            lineas.append(f"ℹ️ La {n} aún no está subida: cuando la subas con /subir te llega sola para TikTok.")
        else:
            i.update(tiktok="pedido", tiktok_fallos=0)
            i.pop("tiktok_reintentar", None)
            lineas.append(f"🎵 Te preparo para TikTok la {n} «{i['titulo']}». Llega en unos minutos.")
    return "\n".join(lineas) or "ℹ️ No he encontrado esas ideas."


def tiktok_pendientes(e, ahora=None):
    """[(clave, idea)] de Shorts de Cacharrear con Juan pedidos para TikTok, los que salen antes primero."""
    ahora = ahora or est.ahora()
    out = []
    for k, v in (e.get("vods") or {}).items():
        if not str(k).startswith(("yt:", "yt_h:")):
            continue
        for i in v.get("ideas") or []:
            r = est.fecha(i.get("tiktok_reintentar"))
            if i.get("tiktok") == "pedido" and i.get("youtube") and (r is None or r <= ahora):
                out.append((k, i))
    return sorted(out, key=lambda ki: ki[1].get("publicar_en") or "")


def crear_clip(e, clave, datos, etiqueta="", ahora=None):
    """La idea del trozo que marca Juan con /clip, ya en el directo `clave`. Los tiempos son los que se ven en YouTube: se
    pasan a los de Twitch si se sabe el desfase. Su número no lo tiene ninguna otra idea de los directos."""
    v = e["vods"][clave]
    tramos = v.get("yt_tramos") or []
    desfase = tramos[0][1] if len(tramos) == 1 and tramos[0][1] is not None else 0.0
    trozos = [[max(0.0, round(a - desfase, 1)), round(b - desfase, 1)] for a, b in datos["trozos"]]
    dura = float(v.get("segundos") or 0)
    if dura and max(b for _, b in trozos) > dura + 5:
        raise FechaMal(f"«{v.get('titulo') or 'ese directo'}» dura {hms(dura)} y pides hasta "
                       f"{hms(max(b for _, b in datos['trozos']))}")
    if datos.get("titulo"):
        from .seleccion import palabras_prohibidas
        if palabras_prohibidas(datos["titulo"]):
            raise FechaMal(f"«{palabras_prohibidas(datos['titulo'])}» no puede ir en el título (YouTube lo castiga)")
    usados = {i["n"] for k, x in e["vods"].items() if canal_de(k) == "directo" for i in x.get("ideas") or []}
    base = max((i["n"] for i in v.get("ideas") or []), default=0)      # (sigue la cuenta de ese directo)
    n = next((x for x in [*range(base + 1, 101), *range(1, 101)] if x not in usados), None)
    if n is None:
        raise FechaMal("no quedan números libres del 1 al 100 para otra idea")
    idea = {"n": n, "inicio": min(a for a, _ in trozos), "fin": max(b for _, b in trozos), "trozos": trozos,
            "titulo": datos.get("titulo") or f"Clip de {etiqueta or 'mi directo'}", "gancho": "", "tipo": "a_mano",
            "vista": "", "accion": None, "estado": "propuesta", "previa": "pedida"}
    if not datos.get("titulo"):
        idea["sin_titulo"] = True
    v.setdefault("ideas", []).append(idea)
    if v.get("estado") not in ("procesando", "pedido", "pendiente"):
        v["actualizado"] = est.iso(ahora or est.ahora())
    return idea


def clips_pendientes(e, ahora=None):
    """[(clave, idea)] de los /clip que aún no se han montado para enseñárselos a Juan."""
    ahora = ahora or est.ahora()
    out = []
    for k, v in (e.get("vods") or {}).items():
        for i in v.get("ideas") or []:
            r = est.fecha(i.get("previa_reintentar"))
            if i.get("previa") == "pedida" and i.get("estado") == "propuesta" and (r is None or r <= ahora):
                out.append((k, i))
    return sorted(out, key=lambda ki: ki[1]["n"])


def _lista(i):
    """En cola y sin espera pendiente tras un fallo."""
    r = est.fecha(i.get("reintentar_en"))
    return i.get("estado") == "en_cola" and (r is None or r <= est.ahora())


def vods_en_cola(e):
    return [vid for vid, v in (e.get("vods") or {}).items() if any(_lista(i) for i in v.get("ideas") or [])]


def en_cola(e, vod_id=None):
    """(vod, ideas pedidas con /subir). Sin vod: el de las últimas ideas o, si no, cualquiera con cola
    (una /subir de un directo anterior no se pierde aunque después se pida otro con /directo)."""
    if not vod_id:
        pendientes = vods_en_cola(e)
        vod_id = e.get("ideas_vod") if e.get("ideas_vod") in pendientes else (pendientes[0] if pendientes else None)
    v = (e.get("vods") or {}).get(vod_id) if vod_id else None
    return vod_id, [i for i in (v or {}).get("ideas") or [] if _lista(i)]


def apuntar_subida(e, idea):
    _gusto(e, "si", idea["titulo"], idea)


_ENLACE_YT = re.compile(r"(?:youtu\.be/|[?&]v=|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})")


def id_de_enlace(texto):
    """Id de YouTube si el texto lleva un enlace de YouTube; si no, None."""
    m = _ENLACE_YT.search(str(texto or ""))
    return m.group(1) if m else None


def dia(creado):
    """«14/12»: el día (en España) en que empezó un directo."""
    f = est.fecha(creado)
    return f.astimezone(MADRID).strftime("%d/%m") if f else ""


def buscar_directo(pedido, vods):
    """«20», «#20», «último», «13/12», el id de Twitch o el enlace (o id) de YouTube → (vod, motivo si no
    se encuentra). `vods`: los de Twitch y los de YouTube que Twitch ya no guarda («yt»: su id de YouTube)."""
    crudo = str(pedido).strip()
    vods = sorted(vods, key=lambda v: v.get("creado") or "", reverse=True)
    if not vods:
        return None, "no encuentro ningún directo guardado (ni en Twitch ni en YouTube)"
    enlace_yt = id_de_enlace(crudo)
    yid = enlace_yt or (crudo if re.fullmatch(r"[A-Za-z0-9_-]{11}", crudo) else None)
    if yid:                                         # (los ids de YouTube distinguen mayúsculas)
        hay = [v for v in vods if v.get("yt") == yid]
        if hay or enlace_yt:
            return (hay[0] if hay else None), "ese enlace no es de ningún directo de Directo con Juan"
    t = _sin_tildes(crudo).strip().lstrip("#").strip()
    if re.fullmatch(r"\d{7,}", t):
        return next((v for v in vods if v["id"] == t), None), "no hay ningún directo con ese id"
    if t in ("ultimo", "el ultimo", "ultima", "ayer", "hoy"):
        return vods[0], ""
    f = re.fullmatch(r"(\d{1,2})/(\d{1,2})", t)
    if f:
        quiero = f"{int(f.group(1)):02d}/{int(f.group(2)):02d}"
        del_dia = [v for v in vods if dia(v.get("creado")) == quiero]
        return (del_dia[0] if del_dia else None), "ese día no hay ningún directo guardado"
    n = re.fullmatch(r"(\d{1,4})", t)
    if n:
        num = n.group(1)
        for patron in (rf"#\s*{num}\b", rf"\b(?:parte|cap[ií]tulo|episodio|d[ií]a|ep\.?)\s*{num}\b", rf"\b{num}\b"):
            hay = [v for v in vods if re.search(patron, v["titulo"], re.I)]
            if hay:
                return hay[0], ""
        return None, f"ningún directo guardado lleva el número {num} en el título"
    hay = [v for v in vods if t in _sin_tildes(v["titulo"])]
    return (hay[0] if hay else None), "no encuentro ningún directo con ese texto en el título"


def lista_directos(vods, n=7):
    d = sorted(vods, key=lambda v: v.get("creado") or "", reverse=True)
    return "\n".join(f"• {v['titulo'][:60]} ({dia(v.get('creado'))})" for v in d[:n])
