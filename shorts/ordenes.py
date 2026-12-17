"""Ideas de Shorts por Telegram y lo que Juan decide con ellas.

Al acabar un directo, la IA (super-ia o Groq) elige hasta 7 momentos, los mira con visión y los
manda al canal de avisos como ideas numeradas. Juan contesta en el canal (el bot es administrador
y lee lo que se publica allí):

  /subir 1 hoy 19:00, 3 sábado 19:00, 5 ya     monta, revisa y sube o programa (hora de Madrid)
  /no 2 4 motivo                               descarta; el motivo se apunta para aprender
  /titulo 3 Nuevo título                       cambia el título antes de subir
  /forzar 3                                    sube aunque el filtro de desnudos haya avisado
  /ideas                                       vuelve a mandar la lista
  /directo 20                                  saca ideas del directo #20 (si Twitch aún lo guarda)
  /ayuda

Lo que acepta y lo que descarta queda en estado.json («gustos») y se le pasa a la IA en los
directos siguientes. Solo se atienden mensajes del chat de TELEGRAM_CHAT_ID.
"""
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import estado as est
from . import red

MADRID = ZoneInfo("Europe/Madrid")
DIAS = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4, "sabado": 5, "domingo": 6}
AYUDA = ("Órdenes (escríbelas aquí):\n"
         "/subir 1 hoy 19:00, 3 sábado 19:00, 5 ya — monta, revisa y sube o programa (hora de España)\n"
         "/no 2 4 motivo — descarta; el motivo me sirve para aprender lo que te gusta\n"
         "/titulo 3 Nuevo título — cambia el título antes de subir\n"
         "/forzar 3 — súbela aunque el filtro de desnudos haya avisado (después de verla)\n"
         "/ideas — vuelve a mandar la lista\n"
         "/directo 20 — saca 5 ideas del directo #20 (Twitch los guarda 7 días)")


def _sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def hms(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def enlace_twitch(vod_id, t):
    t = max(0, int(t))
    return f"https://www.twitch.tv/videos/{vod_id}?t={t // 3600}h{t % 3600 // 60:02d}m{t % 60:02d}s"


# --- Fechas -----------------------------------------------------------------------------

class FechaMal(ValueError):
    pass


def leer_cuando(texto, ahora=None, hora_defecto=(19, 0)):
    """«hoy 19:00», «mañana», «sábado 19h», «20/12 21:30», «ya» → ISO en UTC, o None = ahora mismo."""
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(MADRID)
    t = _sin_tildes(texto or "").strip()
    if not t or re.fullmatch(r"(ya|ahora|ahora mismo|al momento)", t):
        return None
    hora = re.search(r"\b(\d{1,2})(?:[:.h](\d{2})?)?\s*(?:h|horas)?\b(?!/)", re.sub(r"\d{1,2}/\d{1,2}(/\d{2,4})?", "", t))
    h, mi = hora_defecto
    if hora:
        h, mi = int(hora.group(1)), int(hora.group(2) or 0)
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            raise FechaMal(f"hora no válida: {texto!r}")
    dia = ahora.date()
    fecha = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t)
    if fecha:
        anio = int(fecha.group(3) or ahora.year)
        anio += 2000 if anio < 100 else 0
        try:
            dia = datetime(anio, int(fecha.group(2)), int(fecha.group(1))).date()
        except ValueError:
            raise FechaMal(f"fecha no válida: {texto!r}")
    elif "pasado" in t:
        dia = dia + timedelta(days=2)
    elif "manana" in t:
        dia = dia + timedelta(days=1)
    else:
        for nombre, num in DIAS.items():
            if nombre in t:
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

def numeros(texto):
    """«1 3, 5 y 7» → [1, 3, 5, 7] (solo los números que van al principio)."""
    m = re.match(r"\s*((?:\d+\s*(?:,|y\b|e\b)?\s*)+)", texto)
    return ([int(x) for x in re.findall(r"\d+", m.group(1))], texto[m.end():].strip()) if m else ([], texto.strip())


def interpretar(texto):
    """Texto del mensaje → (orden, datos) o None si no es una orden."""
    t = (texto or "").strip()
    m = re.match(r"/(\w+)(?:@\w+)?\s*(.*)", t, re.S)
    if not m:
        return None
    orden, resto = _sin_tildes(m.group(1)), m.group(2).strip()
    if orden == "subir":
        pedidos = []
        for trozo in [x for x in re.split(r"[,;\n]", resto) if x.strip()]:
            nums, cuando = numeros(trozo)
            if not nums:
                raise FechaMal(f"no entiendo «{trozo.strip()}» (ejemplo: /subir 1 hoy 19:00, 3 sábado 19:00)")
            pedidos.append((nums, cuando))
        if not pedidos:
            raise FechaMal("falta qué idea subir (ejemplo: /subir 1 hoy 19:00)")
        return "subir", pedidos
    if orden in ("no", "descartar", "fuera"):
        nums, motivo = numeros(resto)
        return "no", (nums, motivo)
    if orden == "titulo":
        nums, titulo = numeros(resto)
        if len(nums) != 1 or not titulo:
            raise FechaMal("ejemplo: /titulo 3 La osa se lanza a por los ecologistas 🐻")
        return "titulo", (nums[0], titulo[:95])
    if orden == "forzar":
        return "forzar", numeros(resto)[0]
    if orden in ("ideas", "lista"):
        return "ideas", None
    if orden == "directo":
        m2 = re.search(r"\d+", resto)
        if not m2:
            raise FechaMal("ejemplo: /directo 20")
        return "directo", int(m2.group(0))
    if orden in ("ayuda", "help", "start"):
        return "ayuda", None
    return None


# --- Telegram -----------------------------------------------------------------------------

def token_ordenes():
    """Bot propio para las órdenes. NO se usa TELEGRAM_TOKEN para leer: es @yt_video_alerts_bot, el
    de moderación de la comunidad, que está siempre leyendo (getUpdates) desde Render; si otro
    programa leyera con el mismo token, se quitarían los mensajes el uno al otro."""
    return os.environ.get("TELEGRAM_ORDENES_TOKEN", "").strip()


def _api(metodo, datos=None, timeout=30, token=None):
    token = token or token_ordenes() or os.environ.get("TELEGRAM_TOKEN", "")
    return red.pedir(f"https://api.telegram.org/bot{token}/{metodo}", datos=datos or {}, metodo="POST",
                     timeout=timeout)


def mandar(texto):
    if not (os.environ.get("TELEGRAM_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("[telegram] sin TELEGRAM_TOKEN/TELEGRAM_CHAT_ID; no se manda:\n" + texto)
        return False
    ok = True
    for i in range(0, len(texto), 3900):                     # Telegram corta en 4096
        r = _api("sendMessage", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texto[i:i + 3900],
                                 "disable_web_page_preview": True})
        if not r.ok:
            print(f"[telegram] no se pudo mandar ({r.error or r.status}: {r.texto[:150]})")
            ok = False
    return ok


def mandar_video(ruta, texto):
    """Manda una versión ligera del Short (para verlo en el móvil antes de decidir)."""
    import subprocess
    import tempfile
    chat, token = os.environ.get("TELEGRAM_CHAT_ID", ""), token_ordenes() or os.environ.get("TELEGRAM_TOKEN", "")
    if not (chat and token and os.path.exists(ruta)):
        return False
    ligero = os.path.join(tempfile.mkdtemp(prefix="tg_"), "previa.mp4")
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", ruta, "-vf", "scale=540:-2",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "96k",
                        "-movflags", "+faststart", ligero], capture_output=True, timeout=600, check=True)
        p = subprocess.run(["curl", "-sS", "-m", "300", "-o", "/dev/null", "-w", "%{http_code}",
                            "--form-string", f"chat_id={chat}", "--form-string", f"caption={texto[:1000]}",
                            "--form-string", "supports_streaming=true", "-F", f"video=@{ligero};type=video/mp4",
                            f"https://api.telegram.org/bot{token}/sendVideo"],
                           capture_output=True, text=True, timeout=330)
        ok = p.stdout.strip() == "200"
        if not ok:
            print(f"[telegram] el vídeo no se pudo mandar (HTTP {p.stdout.strip() or '?'})")
        return ok
    except (OSError, subprocess.SubprocessError) as ex:
        print(f"[telegram] el vídeo no se pudo preparar ({type(ex).__name__})")
        return False
    finally:
        try:
            os.remove(ligero)
        except OSError:
            pass


def mensajes_nuevos(offset):
    """(mensajes del chat configurado, offset siguiente). Solo texto que empieza por «/»."""
    if not token_ordenes():
        raise RuntimeError("falta TELEGRAM_ORDENES_TOKEN (un bot propio para las órdenes)")
    r = _api("getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": ["channel_post", "message"]},
             token=token_ordenes())
    try:
        j = r.json() if r.ok else {}
    except ValueError:
        j = {}
    if not j.get("ok"):
        raise RuntimeError(f"getUpdates falló ({r.status}: {r.texto[:200]})")
    chat = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    out, siguiente = [], offset
    for u in j.get("result") or []:
        siguiente = max(siguiente, int(u["update_id"]) + 1)
        msg = u.get("channel_post") or u.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != chat:
            continue
        texto = msg.get("text") or ""
        if texto.startswith("/"):
            out.append(texto)
    return out, siguiente


# --- Ideas --------------------------------------------------------------------------------

def crear_ideas(momentos, maximo=7):
    ideas = []
    for i, m in enumerate(momentos[:maximo], 1):
        trozos = m.get("trozos") or [[m["inicio"], m["fin"]]]
        ideas.append({"n": i, "inicio": m["inicio"], "fin": m["fin"], "trozos": trozos, "titulo": m["titulo"],
                      "gancho": m.get("gancho", ""), "tipo": m.get("tipo", ""), "vista": m.get("vista", ""),
                      "accion": m.get("accion"), "estado": "propuesta"})
    return ideas


def mensaje_ideas(vod_id, titulo_vod, ideas):
    lineas = [f"🎬 Ideas de Shorts — {titulo_vod}", ""]
    for i in ideas:
        dur = sum(b - a for a, b in i["trozos"])
        marca = {"propuesta": "", "en_cola": " ⏳", "subida": " ✅", "programada": " 📅",
                 "descartada": " ❌", "frenada": " ⚠️"}.get(i.get("estado"), "")
        extra = f" · racha de {len(i['trozos'])} intentos" if len(i["trozos"]) > 1 else ""
        lineas.append(f"{i['n']}. {i['titulo']}{marca}")
        lineas.append(f"   {hms(i['inicio'])} · {dur:.0f} s{extra} · {enlace_twitch(vod_id, i['inicio'])}")
        if i.get("vista"):
            lineas.append(f"   👁 {i['vista'][:220]}")
        lineas.append("")
    lineas.append("Contesta aquí, por ejemplo: /subir 1 hoy 19:00, 3 sábado 19:00 · /no 2 motivo · /ayuda")
    return "\n".join(lineas)


def texto_gustos(e, maximo=12):
    """Lo aprendido de Juan, para el prompt de la IA."""
    g = e.get("gustos") or {}
    partes = []
    if g.get("si"):
        partes.append("Ejemplos de Shorts que Juan SÍ ha elegido: " + "; ".join(f"«{x}»" for x in g["si"][-maximo:]))
    if g.get("no"):
        partes.append("Ideas que Juan ha DESCARTADO y por qué (no propongas nada parecido): "
                      + "; ".join(g["no"][-maximo:]))
    return "\n".join(partes)


def _apuntar(e, clave, texto):
    g = e.setdefault("gustos", {"si": [], "no": []})
    g.setdefault(clave, []).append(texto[:200])
    g[clave] = g[clave][-40:]


def atender(e, textos, ahora=None):
    """Aplica las órdenes al estado. Devuelve las respuestas para Telegram."""
    respuestas = []
    vod_id = e.get("ideas_vod")
    v = (e.get("vods") or {}).get(vod_id) if vod_id else None
    ideas = {i["n"]: i for i in (v or {}).get("ideas") or []}
    for texto in textos:
        try:
            r = interpretar(texto)
        except FechaMal as ex:
            respuestas.append(f"⚠️ {ex}")
            continue
        if r is None:
            continue
        orden, datos = r
        if orden == "ayuda":
            respuestas.append(AYUDA)
            continue
        if orden == "directo":
            e["pedido_directo"] = datos
            respuestas.append(f"⏳ Me pongo con el directo #{datos}: te mando las ideas con sus vídeos en unos 20-40 min.")
            continue
        if not ideas:
            respuestas.append("No hay ideas pendientes: llegarán cuando acabe el próximo directo.")
            continue
        if orden == "ideas":
            respuestas.append(mensaje_ideas(vod_id, v.get("titulo", ""), list(ideas.values())))
        elif orden == "subir":
            hechas = []
            for nums, cuando_txt in datos:
                try:
                    cuando = leer_cuando(cuando_txt, ahora)
                except FechaMal as ex:
                    respuestas.append(f"⚠️ {', '.join(map(str, nums))}: {ex}")
                    continue
                for n in nums:
                    i = ideas.get(n)
                    if not i:
                        respuestas.append(f"⚠️ No hay idea {n}.")
                    elif i.get("estado") in ("subida", "programada"):
                        respuestas.append(f"ℹ️ La {n} ya está subida: https://youtu.be/{i.get('youtube')}")
                    else:
                        i.update(estado="en_cola", publicar_en=cuando)
                        hechas.append(f"{n} ({bonito(cuando)})")
            if hechas:
                respuestas.append("⏳ Monto y reviso: " + ", ".join(hechas) + ". Te aviso con el enlace.")
        elif orden == "no":
            nums, motivo = datos
            for n in nums:
                i = ideas.get(n)
                if i and i.get("estado") not in ("subida", "programada"):
                    i["estado"] = "descartada"
                    i["motivo"] = motivo
                    _apuntar(e, "no", f"«{i['titulo']}»" + (f" — {motivo}" if motivo else ""))
            respuestas.append(f"❌ Descartadas: {', '.join(map(str, nums))}"
                              + (". Apuntado el motivo para la próxima." if motivo else "."))
        elif orden == "titulo":
            n, titulo = datos
            if n in ideas:
                ideas[n]["titulo"] = titulo
                respuestas.append(f"✏️ Título de la {n}: «{titulo}»")
            else:
                respuestas.append(f"⚠️ No hay idea {n}.")
        elif orden == "forzar":
            for n in datos:
                i = ideas.get(n)
                if i and i.get("estado") == "frenada":
                    i.update(estado="en_cola", revisado_a_mano=True)
                    respuestas.append(f"⏳ La {n} va adelante aunque el filtro avisó.")
                elif i:
                    i["revisado_a_mano"] = True
    return respuestas


def en_cola(e):
    vod_id = e.get("ideas_vod")
    v = (e.get("vods") or {}).get(vod_id) if vod_id else None
    return vod_id, [i for i in (v or {}).get("ideas") or [] if i.get("estado") == "en_cola"]


def apuntar_subida(e, idea):
    _apuntar(e, "si", idea["titulo"])
