"""Orquestación: mirar si hay un directo nuevo, procesarlo (análisis → IA → ideas por Telegram), las
órdenes de Juan (/subir monta y sube), pruebas y diagnóstico.
"""
import collections
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import timedelta

from . import discreto
from . import estado as est
from . import fuente, hls, ia, largos, ordenes, montaje, pausa, perfiles, red, seleccion, twitch, youtube

# «senales» (OpenCV y numpy) se importa solo al analizar: «mirar» y «marcar» corren sin dependencias.

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cargar_conf(ruta=None):
    with open(ruta or os.path.join(RAIZ, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def salida_github(clave, valor):
    ruta = os.environ.get("GITHUB_OUTPUT")
    if ruta:
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(f"{clave}={' '.join(str(valor).split())}\n")   # sin saltos: no inventa otras salidas


def _desde(e, conf):
    d = est.fecha(e.get("desde"))
    return d or est.ahora() - timedelta(hours=conf.get("desde_horas_primera_vez", 30))


# --- mirar: ¿hay un directo terminado sin procesar? (rápido, sin dependencias) -------------

def mirar(conf, ruta_estado, forzar=""):
    e = est.cargar(ruta_estado)
    if forzar:                                      # «modo: ideas» a mano para un VOD concreto
        v = e["vods"].get(str(forzar))
        if v:
            for k in ("momentos", "reserva", "ideas", "siguiente", "error"):
                v.pop(k, None)
            v.update(estado="pendiente", intentos=0)
            est.guardar(e, ruta_estado)
        print(f"[mirar] a mano: {forzar}")
        salida_github("vod", str(forzar))
        return {"id": str(forzar)}
    info = twitch.canal(conf["twitch"], n=10)
    desde, elegido = _desde(e, conf), None
    antiguo = est.ahora() - timedelta(days=conf.get("max_dias_vod", 5))
    for vod in sorted(info["vods"], key=lambda v: v["creado"]):
        v = e["vods"].get(vod["id"], {})
        creado = est.fecha(vod["creado"])
        if v.get("estado") in est.TERMINADOS or not creado or creado < max(desde, antiguo):
            continue
        if vod["segundos"] < conf.get("minimo_minutos_directo", 15) * 60:
            continue
        if not twitch.terminado(vod, info, espera_min=conf.get("espera_tras_directo_min", 15)):
            print(f"[mirar] {vod['id']} «{vod['titulo']}» sigue en directo")
            continue
        if not est.toca(v):
            print(f"[mirar] {vod['id']} espera al {v.get('siguiente')} (estado: {v.get('estado')})")
            continue
        elegido = vod
        break
    if elegido:
        print(f"[mirar] toca procesar {elegido['id']} «{elegido['titulo']}» ({elegido['segundos'] // 60} min)")
    else:
        print(f"[mirar] nada nuevo (en directo: {'sí' if info['en_directo'] else 'no'})")
    salida_github("vod", elegido["id"] if elegido else "")
    return elegido


def _buscar_vod(conf, vod_id, e=None):
    """(vod, info de Twitch). Con el estado `e`: un directo que solo está en YouTube («ytd-…») sale de lo
    apuntado (o de YouTube), y uno que Twitch ya borró (lo guarda 7 días), de lo apuntado si se sabe cuál es
    su copia de YouTube (de ahí se baja)."""
    vod_id = str(vod_id)
    x = ((e or {}).get("vods") or {}).get(vod_id) or {}
    apuntado = ({"id": vod_id, "titulo": x["titulo"], "juego": x.get("juego", ""), "creado": x.get("creado", ""),
                 "segundos": int(x["segundos"])} if x.get("titulo") and x.get("segundos") else None)
    yid = youtube.id_directo(vod_id)
    if yid:
        if apuntado:
            return apuntado, {}
        f = youtube.directo_por_id(youtube.token_acceso(), yid)
        if not f or not f["emitido"]:
            raise youtube.FalloYouTube("ese directo no está (o no es público) en YouTube")
        return {"id": vod_id, "titulo": f["titulo"], "juego": "", "creado": f["creado"], "segundos": f["segundos"]}, {}
    try:
        info = twitch.canal(conf["twitch"], n=10)
        for v in info["vods"]:
            if v["id"] == vod_id:
                return v, info
        return twitch.vod(vod_id), info
    except Exception as ex:
        if apuntado and (x.get("yt_tramos") or x.get("yt_directo")):
            print(f"[procesar] {vod_id}: Twitch no lo da ({type(ex).__name__}); sigo con lo apuntado y su copia de YouTube")
            return apuntado, {}
        raise


def marcar(conf, ruta_estado, vod_id):
    """Antes de procesar: cuenta el intento y deja programado el siguiente por si el trabajo muere."""
    e = est.cargar(ruta_estado)
    e.setdefault("desde", est.iso(_desde(e, conf)))
    vod, _ = _buscar_vod(conf, vod_id, e)
    v = est.entrada(e, vod)
    # Dos rondas casi a la vez pueden elegir el mismo directo; la segunda espera su turno en «procesar» y,
    # cuando entra, la primera ya lo terminó o lo dejó esperando: no se repite (Antigravity, 20-dic).
    # Lo que se fuerza con «ideas» llega como «pendiente» y sí pasa.
    if v.get("estado") in est.TERMINADOS or (v.get("estado") not in (None, "pendiente") and not est.toca(v)):
        print(f"[marcar] {vod_id}: ya está {v['estado']} (siguiente: {v.get('siguiente') or '-'}); no lo repito")
        salida_github("seguir", "no")
        return False
    v["intentos"] = int(v.get("intentos") or 0) + 1
    if v["intentos"] > conf.get("max_intentos", 8):
        est.marcar(v, "error", error=v.get("error") or "demasiados intentos")
    else:
        est.marcar(v, v.get("estado") if v.get("estado") not in (None, "pendiente") else "procesando")
        est.reintento_en(v, conf.get("reintento_si_muere_min", 120))
    est.guardar(e, ruta_estado)
    print(f"[marcar] {vod_id}: intento {v['intentos']} ({v['estado']})")
    salida_github("seguir", "no" if v["estado"] == "error" else "si")
    return v["estado"] != "error"


# --- órdenes por Telegram --------------------------------------------------------------

def leer_ordenes(conf, ruta_estado):
    """Lee lo que Juan ha escrito en el canal, lo aplica y contesta. Deja «montar=si» si hay
    ideas que montar y subir (eso necesita ffmpeg y va en otro paso)."""
    e = est.cargar(ruta_estado)
    tg = e.setdefault("telegram", {})
    if not (ordenes.token_ordenes() and os.environ.get("TELEGRAM_CHAT_ID")):
        print("[ordenes] sin Telegram configurado")
        salida_github("montar", "no")
        return
    try:
        textos, siguiente = ordenes.mensajes_nuevos(int(tg.get("offset") or 0))
    except RuntimeError as ex:
        # No se lee nada (ni avanza el offset): las órdenes siguen ahí para la siguiente ronda. Si pasa una
        # hora seguida (6 rondas), se avisa una vez.
        print(f"[ordenes] {red.sin_urls(ex)}")
        lat = e.setdefault("latido", {})
        lat["fallos_ordenes"] = int(lat.get("fallos_ordenes") or 0) + 1
        if lat["fallos_ordenes"] == 6:
            ordenes.mandar(f"⚠️ Llevo una hora sin poder leer las órdenes de Telegram ({red.sin_urls(ex)[:120]}). "
                           "Lo sigo intentando; lo que escribas no se pierde.")
        try:                                        # (un fallo de Telegram no congela los vídeos nuevos ni los reintentos)
            _videos_largos(e, conf)
        except Exception as ex2:  # noqa: BLE001
            print(f"[largos] fallo: {type(ex2).__name__}: {red.sin_urls(ex2)}")
        est.guardar(e, ruta_estado)
        salida_github("montar", "no")
        return
    print(f"[ordenes] {len(textos)} órdenes nuevas")
    _latido(e)
    _ocultos_ilegibles(e)
    _pedidos_colgados(e)
    lat = e.setdefault("latido", {})
    lat.pop("fallos_ordenes", None)
    hace_falta_yt = any(_orden_de(t) in ("subir", "cola", "calendario") for t in textos)
    toca_revisar = (est.fecha(lat.get("youtube")) or est.ahora() - timedelta(days=1)) < est.ahora() - timedelta(minutes=55)
    programados = None
    if hace_falta_yt or toca_revisar:
        subidas = _subidas_youtube(n=50, e=e)
        if subidas is not None:
            lat["youtube"] = est.iso(est.ahora())
            _avisar_bloqueos(e, subidas)
            if ordenes.sincronizar_horas(e, subidas):
                print("[ordenes] horas cambiadas en Studio: apuntadas")
            try:
                _avisar_choques(e, subidas)
            except Exception as ex:                 # avisar de choques nunca tumba las órdenes
                print(f"[ordenes] horas: {type(ex).__name__}: {red.sin_urls(ex)}")
            if youtube.CADUCA_EN and int(youtube.CADUCA_EN) < 3 * 86400 and not lat.get("aviso_token"):
                ordenes.mandar(f"⚠️ El permiso de YouTube caduca en {int(youtube.CADUCA_EN) // 3600} horas (se creó con el "
                               "proyecto en «Prueba»). Pasa «Autorizar YouTube.bat» en el Windows y pon el token nuevo "
                               "en YT_REFRESH_TOKEN; con el proyecto ya «En producción», el nuevo no caduca.")
                lat["aviso_token"] = est.iso(est.ahora())
            # Todo, también lo ya publicado: /calendario cuenta el Short que ya salió hoy, y un vídeo
            # publicado hace un rato también cuenta para las 2 horas (antes solo pasaba lo programado)
            programados = subidas
    respuestas = ordenes.atender(e, textos, programados=programados)
    # Los enlaces pedidos (pueden ser de un vídeo oculto) salen del estado antes de guardar nada: si este paso
    # muriera a medias, lo que haya en el disco se sube a la rama pública
    pedidos_idiomas = e.pop("_pedidos_idiomas", None) or []
    pedidos_clip = e.pop("_pedidos_clip", None) or []
    votos = e.pop("_votos", None) or []
    pedido, pedido_video = e.pop("pedido_directo", None), e.pop("pedido_video", None)
    tg["offset"] = siguiente
    est.guardar(e, ruta_estado)
    for r in respuestas:
        ordenes.mandar(r)
    try:
        ordenes.marcar_votos(votos)
    except Exception as ex:                         # el ✅ es un adorno: el voto ya está apuntado
        print(f"[telegram] no pude marcar los botones: {type(ex).__name__}")
    for yt_id, idiomas, solo_titulos in pedidos_idiomas:
        try:
            lanzar_idiomas(yt_id, idiomas=idiomas, solo_titulos=solo_titulos)
        except Exception as ex:                     # fallo aislado: nunca tumba el resto de órdenes
            print(f"[ordenes] fallo al despachar /idiomas ({type(ex).__name__})")
            ordenes.mandar(f"⚠️ No pude lanzar cacharrear-idiomas ({type(ex).__name__}).")
    for datos in pedidos_clip:
        try:
            _pedido_clip(conf, e, datos)
        except ordenes.FechaMal as ex:
            ordenes.mandar(f"⚠️ /clip: {ex}.")
        except Exception as ex:                     # fallo aislado: nunca tumba el resto de órdenes
            print(f"[ordenes] /clip falló: {type(ex).__name__}: {red.sin_urls(ex)}")
            ordenes.mandar(f"⚠️ /clip: algo ha fallado al buscar el directo ({type(ex).__name__}). Pídelo otra vez en un rato.")
    procesar_vod = ""
    try:
        procesar_vod = _pedido_directo(conf, e, pedido) if pedido else ""
    except Exception as ex:
        print(f"[ordenes] /directo falló: {type(ex).__name__}: {red.sin_urls(ex)}")
        ordenes.mandar(f"⚠️ /directo {pedido}: algo ha fallado al buscarlo ({type(ex).__name__}). "
                       "Pídelo otra vez en un rato.")
    if pedido_video and not e.get("pedido_video"):  # (/directo con un enlace que no es de un directo pasa a /video)
        e["pedido_video"] = pedido_video
    try:
        _rendimiento_semanal(e)
    except Exception as ex:                         # aprender de las visitas nunca tumba las órdenes
        print(f"[rendimiento] fallo: {type(ex).__name__}: {red.sin_urls(ex)}")
    try:
        _videos_largos(e, conf)
    except Exception as ex:                         # el canal principal nunca tumba las órdenes
        print(f"[largos] fallo: {type(ex).__name__}: {red.sin_urls(ex)}")
    pausa.repartir(e)                               # (lo pedido con YouTube en pausa también espera)
    est.guardar(e, ruta_estado)
    vod_id, cola = ordenes.en_cola(e, _vod_para_analisis(e))
    salida_github("montar", "si" if ordenes.vods_en_cola(e) or ordenes.tiktok_pendientes(e) or ordenes.clips_pendientes(e)
                  else "no")
    salida_github("vod", "" if str(vod_id or "").startswith("yt_h:") else (vod_id or ""))
    salida_github("procesar", procesar_vod)


def _vod_para_analisis(e):
    """El vídeo cuya caché de análisis trae esta ronda (solo cabe una). Primero un directo con cola, que sin
    ella no se puede montar; si no hay, un vídeo 🔧 en cola o con TikTok pendiente (sin su caché, sus
    subtítulos salen con Whisper del tramo que se baja)."""
    cola = ordenes.vods_en_cola(e)
    clips = [k for k, _ in ordenes.clips_pendientes(e)]
    directos = [k for k in cola if not largos.es_largo(k)] or [k for k in clips if not largos.es_largo(k)]
    if e.get("ideas_vod") in directos:
        return e["ideas_vod"]
    if directos:
        return directos[0]
    principal = [k for k in cola if largos.es_largo(k)] + [k for k, _ in ordenes.tiktok_pendientes(e)]
    if e.get("ideas_vod_principal") in principal:
        return e["ideas_vod_principal"]
    return principal[0] if principal else None


def _directos_youtube():
    """Directos ya emitidos del canal de YouTube de Directo con Juan (allí no caducan); None si no contesta."""
    if not os.environ.get("YT_REFRESH_TOKEN"):
        return None
    try:
        return youtube.directos_del_canal(youtube.token_acceso())
    except Exception as ex:                         # sin YouTube, /directo sigue con lo de Twitch
        print(f"[ordenes] YouTube no da la lista de directos: {type(ex).__name__}")
        return None


def _mismo_directo(y, tw):
    """¿El directo de YouTube es la copia del VOD de Twitch? Se emiten a la vez: misma hora de inicio
    (±15 min) o mismo título el mismo día (si YouTube lo partió en varios vídeos)."""
    ty, tt = est.fecha(y.get("creado")), est.fecha(tw.get("creado"))
    if not (ty and tt):
        return False
    dif = abs((ty - tt).total_seconds())
    return dif <= 15 * 60 or (dif <= 12 * 3600 and youtube._normal(y["titulo"]) == youtube._normal(tw["titulo"]))


def candidatos_directo(e, de_twitch, de_youtube):
    """Lo que se puede pedir con /directo: los VOD de Twitch y, de YouTube, los directos que Twitch ya no
    guarda. Uno que ya se trabajó cuando estaba en Twitch sigue con su clave (y sus ideas) si se sabe cuál es
    su copia de YouTube; si no, va como «ytd-<id>», con los tiempos de YouTube."""
    out = [dict(v, fuente="twitch") for v in de_twitch]
    copia = {}                                      # id de YouTube → clave de Twitch ya trabajada
    for k, x in (e.get("vods") or {}).items():
        if largos.es_largo(k) or youtube.id_directo(k) or not (x.get("titulo") and x.get("segundos")):
            continue
        for vid in [t[0] for t in x.get("yt_tramos") or [] if t[1] is not None] + [x.get("yt_directo")]:
            if vid:
                copia.setdefault(vid, k)
    for y in de_youtube:
        tw = next((c for c in out if c["fuente"] == "twitch" and _mismo_directo(y, c)), None)
        if tw:                                      # Twitch aún lo tiene: se pide con su id de Twitch
            tw.setdefault("yt", y["id"])
            continue
        k = copia.get(y["id"])
        if k:
            x = e["vods"][k]
            out.append({"id": k, "titulo": x["titulo"], "creado": x.get("creado") or y["creado"],
                        "segundos": x["segundos"], "juego": x.get("juego", ""), "fuente": "youtube", "yt": y["id"],
                        "edad": bool(y.get("edad"))})
        else:
            out.append({"id": youtube.DIRECTO_YT + y["id"], "titulo": y["titulo"], "creado": y["creado"],
                        "segundos": y["segundos"], "juego": "", "fuente": "youtube", "yt": y["id"],
                        "edad": bool(y.get("edad"))})
    return out


def _pedido_directo(conf, e, pedido):
    """/directo N: busca el directo (en Twitch y, si ya lo borró, en YouTube) y lanza el trabajo aparte.
    Devuelve el vod si hay que procesarlo aquí mismo."""
    if not pedido:
        return ""
    enlace = ordenes.id_de_enlace(pedido)
    try:
        de_twitch = twitch.canal(conf["twitch"], n=10)["vods"]
    except Exception as ex:
        print(f"[ordenes] /directo: Twitch no contesta ({type(ex).__name__})")
        de_twitch = None
    de_youtube = _directos_youtube()
    if de_twitch is None and de_youtube is None:
        ordenes.mandar(f"⚠️ /directo {pedido}: ni Twitch ni YouTube contestan ahora. Pídelo otra vez en un rato.")
        return ""
    candidatos = candidatos_directo(e, de_twitch or [], de_youtube or [])
    if enlace and not any(c.get("yt") == enlace for c in candidatos):
        e["pedido_video"] = pedido                  # no es un directo de Directo con Juan: vídeo de Cacharrear 🔧
        return ""
    vod, motivo = ordenes.buscar_directo(pedido, candidatos)
    if not vod:
        nota = ("\n(YouTube no ha contestado: solo he mirado en Twitch)" if de_youtube is None else
                "\n(Twitch no ha contestado: solo he mirado en YouTube)" if de_twitch is None else "")
        ordenes.mandar(f"⚠️ /directo {pedido}: {motivo}. Los últimos que encuentro (Twitch y YouTube):\n"
                       f"{ordenes.lista_directos(candidatos)}{nota}\n"
                       "Escribe /directo y el número que lleva tras «#», /directo último o /directo 13/12.")
        return ""
    if vod.get("fuente") == "youtube" and vod.get("edad"):
        # Sin iniciar sesión YouTube no deja bajar un vídeo con restricción de edad (y las cookies no van
        # en la nube): mejor decirlo ya que lanzar un trabajo de una hora que va a fallar.
        en_twitch = [c for c in candidatos if c["fuente"] == "twitch"]
        ordenes.mandar(f"⚠️ /directo {pedido}: Twitch ya borró «{vod['titulo']}» (guarda los directos 7 días) y en "
                       "YouTube tiene restricción de edad, así que YouTube no deja bajarlo sin iniciar sesión. Si la "
                       "restricción la pusiste tú, quítala en YouTube Studio y vuelve a pedirlo; si la puso YouTube, "
                       "solo se puede apelar desde Studio." + (f"\nTwitch aún guarda estos (pídelos antes de que caduquen):\n"
                                         f"{ordenes.lista_directos(en_twitch)}" if en_twitch else ""))
        return ""
    procesar_vod = ""
    v = est.entrada(e, vod)
    pedido_en = est.fecha(v.get("pedido_en")) if v.get("estado") == "pedido" else None
    if pedido_en and est.ahora() - pedido_en < timedelta(minutes=250):   # (como _pedidos_colgados: luego se libera)
        ordenes.mandar(f"⏳ Ya estoy con «{vod['titulo']}»: te mando las ideas en cuanto acabe.")
        return ""
    for k in ("momentos", "reserva", "siguiente", "error"):   # las ideas de antes se quedan
        v.pop(k, None)
    v["intentos"] = 0
    # Va en un trabajo aparte para que /subir, /cola… no esperen los 30-40 min del análisis.
    lanzado = lanzar_directo(vod["id"])
    if lanzado is not False:                        # True, o None si no se sabe (error de red): no duplicar
        est.marcar(v, "pedido", pedido_en=est.iso(est.ahora()))
    else:
        est.marcar(v, "pendiente")
        procesar_vod = vod["id"]                    # sin poder lanzarlo aparte: aquí mismo
    de_yt = vod.get("fuente") == "youtube"
    print(f"[ordenes] /directo: {vod['id']}" + (" (de YouTube)" if de_yt else ""))
    # De YouTube hay que bajar el directo entero en 720p: el 19-dic, 3 h tardaron 66 min en bajar y 95 en total
    espera = "1-2 horas, porque hay que bajarlo entero" if de_yt else "unos 30-40 min"
    ordenes.mandar(f"⏳ Me pongo con «{vod['titulo']}»" + (" (Twitch ya lo borró: lo saco de YouTube)" if de_yt else "")
                   + f". Te mando 5 ideas con sus vídeos en {espera}. Mientras, puedes seguir mandando órdenes.")
    return procesar_vod


def _pedido_clip(conf, e, datos):
    """/clip 24 2:11:30 2:14:10: apunta ese trozo como una idea más de su directo; el trabajo de montar le pone título y
    se lo enseña a Juan. Sin decir el directo, el último. Se busca primero entre los ya conocidos y, si no está, en Twitch
    y YouTube. Quien sabe qué ha sido bueno es quien jugaba: del #24, la IA mandó cinco flojas (Juan, 31-dic)."""
    pedido = datos["directo"] or "último"
    if _clip_largo(conf, e, datos):
        return
    sabidos = [{"id": k, "titulo": x["titulo"], "creado": x.get("creado") or "", "segundos": x.get("segundos"),
                "yt": youtube.id_directo(k) or x.get("yt_directo")}
               for k, x in e["vods"].items() if not largos.es_largo(k) and x.get("titulo") and x.get("segundos")]
    vod, _ = ordenes.buscar_directo(pedido, sabidos)
    if vod and ordenes._sin_tildes(pedido).strip().startswith("ultim"):
        vod = None                                  # («último» puede ser uno que aún no se ha mirado)
    if not vod:
        try:
            de_twitch = twitch.canal(conf["twitch"], n=10)["vods"]
        except Exception as ex:
            print(f"[ordenes] /clip: Twitch no contesta ({type(ex).__name__})")
            de_twitch = []
        candidatos = candidatos_directo(e, de_twitch, _directos_youtube() or [])
        vod, motivo = ordenes.buscar_directo(pedido, candidatos or sabidos)
        if not vod:
            ordenes.mandar(f"⚠️ /clip: {motivo}. Los últimos que encuentro:\n{ordenes.lista_directos(candidatos or sabidos)}\n"
                           "Escribe el número que lleva tras «#»: /clip 24 2:11:30 2:14:10")
            return
        if vod.get("fuente") == "youtube" and vod.get("edad"):
            ordenes.mandar(f"⚠️ /clip: «{vod['titulo']}» solo está en YouTube y tiene restricción de edad: no me deja bajarlo.")
            return
    est.entrada(e, vod)
    v = e["vods"][vod["id"]]
    clave, perfil = perfiles.para_juego(v.get("juego") or "", v.get("titulo") or "")
    idea = ordenes.crear_clip(e, vod["id"], datos, perfiles.etiqueta_juego(v.get("juego") or "", perfil))
    dur = ordenes.duracion_idea(idea)
    print(f"[ordenes] /clip: idea {idea['n']}, {len(idea['trozos'])} trozo(s), {dur:.0f} s")
    ordenes.mandar(f"✂️ Idea {idea['n']}: «{v['titulo']}», "
                   + " + ".join(f"{ordenes.hms(a)}-{ordenes.hms(b)}" for a, b in datos["trozos"]) + f" ({dur:.0f} s). "
                   "Te mando el vídeo en unos 10 minutos para que lo veas antes de subirlo."
                   + ("\n⚠️ Pasa de 1 minuto: si suena música con derechos, YouTube puede bloquearlo."
                      if ordenes.es_de_mas_de_un_minuto(idea) else ""))


def _clip_largo(conf, e, datos):
    """/clip con el enlace de un vídeo de Cacharrear con Juan: True si lo era (apuntado o con su aviso). Un directo de
    Directo con Juan, o un enlace que no se puede leer, sigue por el camino de siempre."""
    yt_id = _id_de(datos["directo"]) if "youtu" in datos["directo"].lower() else None
    if not yt_id or not largos.credenciales() or any(
            yt_id == (youtube.id_directo(k) or x.get("yt_directo")) for k, x in e["vods"].items() if not largos.es_largo(k)):
        return False
    token = largos.acceso()
    video = largos.info_video(token, yt_id)
    if not video or not video.get("canal") or video["canal"] != largos.canal_principal(conf, token):
        return False
    if video.get("privacidad") != "public" or video.get("emision", "none") != "none":
        ordenes.mandar("⚠️ /clip: ese vídeo de Cacharrear con Juan aún no es público, y así no lo corto. Pídelo cuando salga.")
        return True
    largos.hacer_publico(e, video)                  # (si se trabajó en Oculto, sigue con sus ideas y sus números)
    idea = largos.crear_clip(e, video, datos)
    dur = ordenes.duracion_idea(idea)
    print(f"[ordenes] /clip: idea {idea['n']} 🔧, {len(idea['trozos'])} trozo(s), {dur:.0f} s")
    ordenes.mandar(f"✂️ 🔧 Idea {idea['n']}: «{video['titulo']}», "
                   + " + ".join(f"{ordenes.hms(a)}-{ordenes.hms(b)}" for a, b in datos["trozos"]) + f" ({dur:.0f} s). "
                   "Te mando el vídeo en unos 10 minutos para que lo veas antes de subirlo.")
    return True


_ID_YT = re.compile(r"(?:youtu\.be/|[?&]v=|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})")


def _id_de(pedido):
    """Id de YouTube de un enlace o de un id escrito tal cual (11 caracteres); None si no lo es."""
    m = _ID_YT.search(pedido)
    if m:
        return m.group(1)
    t = pedido.strip()
    return t if re.fullmatch(r"[A-Za-z0-9_-]{11}", t) else None


def _lanzar_largo(e, video, aviso):
    """Reserva la decena de números, lanza el trabajo «largo» y lo apunta. False si GitHub no lo aceptó
    (se reintenta en la siguiente vuelta: queda «esperando»). Los vídeos `unlisted` van en modo discreto."""
    oculto = video.get("privacidad") == "unlisted"
    if oculto:
        largos.enmascarar(video.get("id", ""))
        largos.enmascarar(video.get("titulo", ""))
    else:
        largos.hacer_publico(e, video)              # (si se trabajó en Oculto, sigue con sus ideas y sus números)
    v = largos.entrada(e, video, discreto=oculto)
    for k in ("momentos", "reserva", "siguiente", "error"):
        v.pop(k, None)
    reserva_ref = largos.huella_largo(video["id"]) if oculto else video["id"]
    base = largos.siguiente_decena(e, reservar_para=reserva_ref)
    v["base"] = base
    lanzado = (lanzar_directo(video["id"], modo="largo", base=base, oculto=True)
               if oculto else lanzar_directo(video["id"], modo="largo", base=base))
    if lanzado is False:
        est.marcar(v, "esperando", motivo="no se pudo lanzar")
        est.reintento_en(v, 30)
        v["fallos_lanzar"] = int(v.get("fallos_lanzar") or 0) + 1
        print(f"[largos] no pude lanzar {'(oculto)' if oculto else video['id']}: se reintenta en 30 min")
        if v["fallos_lanzar"] == 2:                 # (una vez, al segundo: no en silencio)
            ordenes.mandar(f"⚠️ 🔧 GitHub no me deja lanzar el trabajo de «{video.get('titulo') or video['id']}» "
                           f"(2 intentos). Lo sigo intentando cada 30 min; si corre prisa, pídelo con "
                           f"/video https://youtu.be/{video['id']}")
        return False
    v.pop("fallos_lanzar", None)
    est.marcar(v, "pedido", pedido_en=est.iso(est.ahora()))
    if aviso:
        ordenes.mandar(aviso)
    return True


def _siguiente_del_lote(e):
    """Un vídeo de la cola del lote por ronda. Lo lanza «ordenes», que nunca corre dos veces a la vez: así la
    decena se reserva siempre en un solo sitio (antes el lote reservaba por su cuenta y podía coger la misma que
    un /video a la vez; lo vio Antigravity y la cola la propuso Gemini, 20-dic) y los vídeos salen espaciados
    cada 10 min sin trabajos esperando dormidos."""
    cola = e.get("cola_lote") or []
    while cola:
        video = cola.pop(0)
        v = e["vods"].get(largos.PREFIJO + video["id"]) or {}
        if v.get("ideas") or largos.en_marcha(e, video["id"]) or v.get("estado") in ("pedido", "esperando"):
            continue                                # ya hecho o en marcha mientras esperaba
        quedan = f" (quedan {len(cola)} en la cola)" if cola else " (es el último del lote)"
        _lanzar_largo(e, video, f"⏳ 🔧 Lote: me pongo con «{video.get('titulo') or video['id']}»{quedan}.")
        break
    if not cola:
        e.pop("cola_lote", None)


def _videos_largos(e, conf=None):
    """Vídeos largos nuevos de Cacharrear con Juan (cada 30 min), los pedidos con /video y los que
    esperaban (estreno sin emitir, subtítulos aún no listos, proxy caído)."""
    if not largos.credenciales():
        if e.pop("pedido_video", None):
            ordenes.mandar("⚠️ /video: falta la clave de YouTube del canal principal (YT_REFRESH_TOKEN_PRINCIPAL).")
        return
    lat = e.setdefault("latido", {})
    try:
        largos.reenviar_avisos(e)                   # (ideas que Telegram no aceptó en su momento)
    except Exception as ex:  # noqa: BLE001
        print(f"[largos] reenviar ideas: {type(ex).__name__}")
    pedido = e.pop("pedido_video", None)
    toca = (est.fecha(lat.get("principal")) or est.ahora() - timedelta(days=1)) < est.ahora() - timedelta(minutes=29)
    esperando = [k for k, v in e["vods"].items() if largos.es_largo(k) and v.get("estado") == "esperando" and est.toca(v)]
    if pausa.activa(e):                             # YouTube en pausa: lo automático espera (/video, no: tiene plan B)
        toca, esperando = False, []
    else:
        _siguiente_del_lote(e)
    if not (pedido or toca or esperando):
        return
    try:
        token = largos.acceso()
    except Exception as ex:                         # sin YouTube del canal principal, lo demás sigue
        print(f"[largos] no pude entrar en el canal principal: {type(ex).__name__}")
        if pedido:
            ordenes.mandar(f"⚠️ /video: YouTube no me deja entrar ahora en Cacharrear con Juan ({type(ex).__name__}). "
                           "Pídelo otra vez en un rato.")
        return
    if pedido:
        try:
            if ordenes._sin_tildes(pedido).strip().startswith("ultimo"):
                todos = [x for x in youtube.listar_subidas(token, n=50)   # sin directos ni Shorts (≤ 3 min)
                         if not x.get("directo") and x["segundos"] > 180 and x["privacidad"] == "public"
                         and x.get("emision", "none") == "none"]
                elegido = todos[0] if todos else None
                motivo = "no hay ningún vídeo largo público en el canal"
            else:
                vid = _id_de(pedido)
                info = largos.info_video(token, vid) if vid else None
                elegido, motivo = None, "eso no parece un enlace de YouTube (pega el enlace del vídeo)"
                if vid and not info:
                    motivo = "no encuentro ese vídeo en Cacharrear con Juan"
                elif info and info.get("privacidad") == "private":
                    motivo = ("ese vídeo es privado o está programado (sin cookies, yt-dlp no puede bajarlo). "
                              "Ponlo en Oculto, pídelo con /video <enlace>, elige con /subir y prográmalo en YouTube Studio "
                              "cuando te lleguen los enlaces de los Shorts")
                elif info and info.get("privacidad") not in ("public", "unlisted"):
                    motivo = "ese vídeo no es público ni oculto"
                elif info and info.get("emision", "none") != "none":
                    motivo = "ese vídeo aún no ha salido (estreno o directo por empezar)"
                elif info and info.get("canal") and info["canal"] != youtube.canal_del_token(token)[0]:
                    motivo = "ese vídeo no es de Cacharrear con Juan"
                elif info and info["segundos"] <= 180:
                    motivo = "es un Short; las ideas salen de vídeos largos"
                elif info:
                    elegido = info          # (público u oculto del canal, en modo discreto si es unlisted)
            if not elegido:
                ordenes.mandar(f"⚠️ /video: {motivo}.")
            elif largos.en_marcha(e, elegido["id"]):
                ordenes.mandar(f"⏳ 🔧 Ya estoy con «{elegido['titulo']}»; te llegan las ideas en unos minutos.")
            else:
                aviso_ok = (f"⏳ 🔧 Me pongo con «{elegido['titulo']}» (en Oculto, modo discreto). Te mando ideas de Shorts en "
                            "unos minutos. No lo programes hasta que hayas pedido las que quieras con /subir y te lleguen "
                            "sus enlaces: privado o programado no puedo bajarlo."
                            if elegido.get("privacidad") == "unlisted"
                            else f"⏳ 🔧 Me pongo con «{elegido['titulo']}». Te mando ideas de Shorts en unos minutos.")
                _lanzar_largo(e, elegido, aviso_ok)
        except Exception as ex:
            print(f"[largos] /video falló: {type(ex).__name__}: {red.sin_urls(ex)}")
            ordenes.mandar(f"⚠️ /video: algo falló al buscarlo ({type(ex).__name__}). Pídelo otra vez en un rato.")
    for k in esperando:                             # reintentos (cada uno ya avisó la primera vez)
        v = e["vods"][k]
        if largos.es_oculto(k):
            try:
                yt_real, _ = largos.resolver_id_y_titulo(v)
            except (ValueError, RuntimeError):
                continue
            lanzado = lanzar_directo(yt_real, modo="largo", base=v.get("base"), oculto=True)
        else:
            lanzado = lanzar_directo(k[len(largos.PREFIJO):], modo="largo", base=v.get("base"))
        if lanzado is not False:
            est.marcar(v, "pedido", pedido_en=est.iso(est.ahora()), motivo=v.get("motivo"))
    if not toca:
        return
    try:
        lista = largos.nuevos(e, conf or cargar_conf(), token)
        lat["principal"] = est.iso(est.ahora())
    except Exception as ex:
        print(f"[largos] no pude mirar el canal principal: {type(ex).__name__}")
        return
    for video in lista:
        if not largos.en_marcha(e, video["id"]):
            _lanzar_largo(e, video, f"⏳ 🔧 Vídeo nuevo en Cacharrear con Juan: «{video.get('titulo') or video['id']}». "
                                    "Te mando ideas de Shorts en unos minutos.")


def lote_largos(conf, ruta_estado, pedido):
    """«top7-2026»: los 7 vídeos largos más vistos de 2026 del canal principal → un trabajo «largo»
    por vídeo, cada uno con su decena de números (11-15, 21-25…). Lo pide Juan a mano.
    «ids:<id>,<id>»: esos vídeos concretos (públicos y del canal principal)."""
    if pedido.startswith("lista"):                  # diagnóstico: solo vídeos públicos en el registro
        todos = largos.catalogo(largos.acceso())
        publicos = [x for x in todos if x["privacidad"] == "public"]
        print(f"[lista] {len(todos)} subidas, {len(publicos)} públicas")
        for x in sorted(publicos, key=lambda x: -x["vistas"])[:40]:
            tipo = "directo" if x["directo"] else ("estreno" if x["estreno"] else "vídeo")
            print(f"[lista] {x['publicado'][:10]} {x['vistas']:>7} vistas {x['segundos'] // 60:>4} min {tipo:8} "
                  f"| {x['id']} {x['titulo'][:80]}")
        return
    m = re.fullmatch(r"top(\d+)-(\d{4})", pedido)
    ids = re.findall(r"[A-Za-z0-9_-]{11}", pedido[4:]) if pedido.startswith("ids:") else []
    if not m and not ids:
        raise SystemExit("usa top7-2026 o ids:<id>,<id>")
    e = est.cargar(ruta_estado)
    if ids:                                         # vídeos concretos (p. ej., para probar el juez)
        token = largos.acceso()                     # solo públicos: el registro de Actions es público
        canal = largos.canal_principal(conf, token)  # …y solo del canal principal (auditoría del 20-dic)
        videos = [x for x in (largos.info_video(token, i) for i in ids[:10])
                  if x and x.get("privacidad") == "public" and not x.get("directo")
                  and canal and x.get("canal") == canal]
        lineas = [f"🔧 Me pongo con {len(videos)} vídeo(s) de Cacharrear con Juan, ya con el juez nuevo:"]
    else:
        n, anio = int(m.group(1)), int(m.group(2))
        videos = largos.mas_vistos(largos.acceso(), anio, n)
        lineas = [f"🔧 Los {len(videos)} vídeos de Cacharrear con Juan más vistos entre los publicados en {anio} "
                  "(por visualizaciones; los estrenos cuentan, los directos y los Shorts no):"]
    # No lanza nada ni reserva números: los apunta en «cola_lote» y la ronda de órdenes saca uno cada 10 min
    # (ver _siguiente_del_lote). Los números de cada vídeo llegan con sus ideas.
    cola = e.setdefault("cola_lote", [])
    en_cola, apuntados = {x["id"] for x in cola}, 0
    for k, x in enumerate(videos, 1):
        v = e["vods"].get(largos.PREFIJO + x["id"]) or {}
        vistas = f"{x['vistas']:,}".replace(",", ".")
        if v.get("ideas"):
            ns = [i["n"] for i in v["ideas"]]
            lineas.append(f"{k}. «{x['titulo'][:70]}» ({vistas}): ya tiene ideas ({min(ns)}-{max(ns)})")
            continue
        if largos.en_marcha(e, x["id"]) or v.get("estado") in ("pedido", "esperando"):
            lineas.append(f"{k}. «{x['titulo'][:70]}» ({vistas}): ya estoy con él")
            continue
        if x["id"] in en_cola:
            lineas.append(f"{k}. «{x['titulo'][:70]}» ({vistas}): ya estaba en la cola")
            continue
        cola.append({"id": x["id"], "titulo": x.get("titulo", ""), "segundos": x.get("segundos", 0)})
        en_cola.add(x["id"])
        apuntados += 1
        lineas.append(f"{k}. «{x['titulo'][:70]}» ({vistas}) → a la cola")
        print(f"[lote] {x['id']} {x['vistas']} vistas → a la cola")
    if not cola:
        e.pop("cola_lote", None)
    est.guardar(e, ruta_estado)
    pie = (f"\n\nLos lanzo de uno en uno, uno cada 10 min ({len(cola)} en la cola): cada vídeo te manda sus ideas "
           "con su número cuando termina.") if apuntados else ""
    ordenes.mandar("\n".join(lineas) + pie)


def _orden_de(texto):
    try:
        r = ordenes.interpretar(texto)
    except ordenes.FechaMal:
        return None
    return r[0] if r else None


def _avisar_choques(e, subidas):
    """Un aviso (una vez por pareja) si en un canal un Short y un vídeo largo o estreno salen a menos de
    2 horas: pasa si Juan programa un vídeo en Studio encima de un Short que ya estaba."""
    ahora = est.ahora()
    vistos = e.setdefault("avisos_choque", [])
    for canal, s_, v in ordenes.choques_short_video(e, subidas):
        if max(s_[0], v[0]) < ahora:
            continue
        # (en huella: la rama es pública, y esto lleva ids y títulos de lo que aún no ha salido)
        clave = discreto.huella_aviso(f"{s_[3] or s_[1][:30]}|{v[3]}|{est.iso(s_[0])}|{est.iso(v[0])}")
        if clave in vistos:
            continue
        vistos.append(clave)
        n = next((i["n"] for x in e["vods"].values() for i in x.get("ideas") or [] if s_[3] and i.get("youtube") == s_[3]), None)
        donde = f"https://studio.youtube.com/video/{s_[3]}/edit" if s_[3] else "con /cancelar y otra hora"
        nueva, _ = ordenes.hora_short(e, subidas, est.iso(s_[0]), idea={"youtube": s_[3], "titulo": s_[1]}, canal=canal)
        consejo = (f"Pásalo a las {est.fecha(nueva).astimezone(ordenes.MADRID):%H:%M} del mismo día (2 horas antes del vídeo)"
                   if nueva and nueva < est.iso(v[0]) else
                   f"Pásalo a las {est.fecha(nueva).astimezone(ordenes.MADRID):%H:%M} (2 horas después del vídeo)" if nueva
                   else "Ese día no cabe con 2 horas de margen: pásalo a otro día")
        ordenes.mandar(f"⚠️ {ordenes.NOMBRE_CANAL[canal]}: el {ordenes.bonito(est.iso(s_[0]))} sale el Short "
                       f"{f'{n} ' if n else ''}«{s_[1][:60]}» y el {ordenes.bonito(est.iso(v[0]))} el vídeo «{v[1][:60]}». "
                       f"{consejo}: {donde}")
        print(f"[ordenes] aviso de choque entre un Short y un vídeo ({canal})")   # (cuándo salen, solo a Telegram)
    del vistos[:-60]


def calendario(conf, ruta_estado, dias=14):
    """Modo «calendario»: ¿un Short cada día en cada canal? Al registro (público) solo va cuántos hay cada día; las
    horas, los vídeos largos programados y los títulos, solo a Telegram."""
    e = est.cargar(ruta_estado)
    programados = _subidas_youtube(n=50)
    tabla = ordenes.shorts_por_dia(e, programados, dias)
    for canal, por_dia in tabla.items():
        for f, lista in por_dia.items():
            print(f"[calendario] {f.isoformat()} {canal:9} {len(lista)}" + ("  ⚠️ hueco" if not lista else ""))
    choques = len(ordenes.choques_short_video(e, programados))
    if choques:
        print(f"[calendario] ⚠️ {choques} choque(s) entre un Short y un vídeo (el detalle, en Telegram)")
    ordenes.mandar(ordenes.texto_calendario(e, programados, dias))


def _subidas_youtube(n=20, e=None):
    """Las últimas subidas de los dos canales. Con `e`, avisa (como mucho una vez al día) si Google ha
    caducado el permiso: antes se apuntaba en memoria, que se pierde en cada ronda, y avisaba cada hora."""
    if not os.environ.get("YT_REFRESH_TOKEN"):
        return None
    try:
        acceso = youtube.token_acceso()
    except Exception as ex:                         # sin YouTube, las órdenes siguen
        print(f"[ordenes] YouTube no contesta: {type(ex).__name__}")
        lat = (e or {}).setdefault("latido", {}) if e is not None else None
        if "invalid_grant" in str(ex) and lat is not None and \
                (est.fecha(lat.get("aviso_invalid_grant")) or est.ahora() - timedelta(days=2)) < est.ahora() - timedelta(days=1):
            ordenes.mandar("⚠️ Google ha caducado el permiso de YouTube: no puedo subir Shorts. Hay que pasar "
                           "«Autorizar YouTube.bat» en el Windows y poner el token nuevo en YT_REFRESH_TOKEN.")
            lat["aviso_invalid_grant"] = est.iso(est.ahora())
        return None
    if youtube.CADUCA_EN:
        print(f"[ordenes] el permiso de YouTube caduca en {int(youtube.CADUCA_EN) // 3600} h")
    try:
        subidas = [dict(x, canal="directo") for x in youtube.listar_subidas(acceso, n=n)]
    except Exception as ex:
        print(f"[ordenes] YouTube no contesta: {type(ex).__name__}")
        return None
    # Lo del canal principal también, para que /subir compare solo con lo del mismo canal
    if largos.credenciales():
        caduca = youtube.CADUCA_EN                  # que la clave del principal no tape el aviso de caducidad
        try:
            # Con los directos y los estrenos largos: un Short no puede caer a menos de 2 h de ellos
            subidas += [dict(x, canal="principal") for x in youtube.listar_subidas(largos.acceso(), n=n)]
        except Exception as ex:
            print(f"[ordenes] YouTube (canal principal) no contesta: {type(ex).__name__}")
            lat = e.setdefault("latido", {}) if e is not None else None
            if "invalid_grant" in str(ex) and lat is not None and (est.fecha(lat.get("aviso_invalid_grant_principal"))
                                                               or est.ahora() - timedelta(days=2)) < est.ahora() - timedelta(days=1):
                ordenes.mandar("⚠️ Google ha caducado el permiso de YouTube de Cacharrear con Juan: no veo sus vídeos "
                               "nuevos ni puedo subir sus Shorts. Hay que pasar «Autorizar YouTube canal principal.bat» "
                               "y poner el token nuevo en YT_REFRESH_TOKEN_PRINCIPAL.")
                lat["aviso_invalid_grant_principal"] = est.iso(est.ahora())
        youtube.CADUCA_EN = caduca
    return subidas


def _avisar_bloqueos(e, subidas):
    """Avisa una vez por vídeo si YouTube lo ha rechazado o restringido (p. ej. Content ID)."""
    vistos = e.setdefault("avisos_yt", [])
    # Qué dice la API de los Shorts de más de 1 minuto (con una reclamación de Content ID, YouTube los bloquea): sin
    # ids ni títulos, para saber en qué campo se ve un bloqueo de verdad
    largos_ = collections.Counter(
        (x.get("estado_subida") or "-", x.get("rechazo") or "-", "sí" if x.get("region") else "no")
        for x in subidas if 60 < (x.get("segundos") or 0) <= 180 and not x.get("directo"))
    for (subida, rechazo, region), k in sorted(largos_.items(), key=str):
        print(f"[bloqueos] {k} Shorts de más de 60 s: uploadStatus={subida} rejectionReason={rechazo} "
              f"regionRestriction={region}")
    for x in subidas:
        marca = discreto.huella_aviso(f"yt|{x['id']}")   # (el estado es público, y el vídeo puede estar programado)
        if x["bloqueo"] and marca not in vistos:
            cuando = f" (sale el {ordenes.bonito(x['publicar_en'])})" if x.get("publicar_en") else ""
            ordenes.mandar(f"⚠️ YouTube ha puesto problemas a «{x['titulo']}»{cuando}: {x['bloqueo']}"
                           + (" — dura más de 60 s, puede ser Content ID" if x["segundos"] > 60 else "")
                           + f".\nMíralo en Studio: https://studio.youtube.com/video/{x['id']}/edit")
            vistos.append(marca)
    e["avisos_yt"] = vistos[-60:]


def preparar_directo(ruta_estado, vod_id):
    """Por si el trabajo de /directo arranca antes de que la ronda guarde el «pedido»: se vuelve a
    preparar aquí (sin momentos de antes, las ideas se quedan)."""
    e = est.cargar(ruta_estado)
    v = e["vods"].get(str(vod_id))
    if v:
        for k in ("momentos", "reserva", "siguiente", "error"):
            v.pop(k, None)
        v["intentos"] = 0
        est.marcar(v, "pedido", pedido_en=v.get("pedido_en") or est.iso(est.ahora()))
        est.guardar(e, ruta_estado)


def soltar_directo(ruta_estado, vod_id):
    """El trabajo de /directo falló (ya se avisa): que no siga «pedido», para poder pedirlo otra vez enseguida."""
    e = est.cargar(ruta_estado)
    v = e["vods"].get(str(vod_id))
    if v and v.get("estado") == "pedido":
        est.marcar(v, "error", error="el trabajo de /directo falló")
        v.pop("pedido_en", None)
        est.guardar(e, ruta_estado)


def clave_cache_directo(ruta_estado, vod_id):
    """La clave de la caché del análisis de un directo ("" = sin caché). Lleva su id y se ve en el registro: solo si es de
    Twitch o ya está en el estado, que es público."""
    if str(vod_id).isdigit() or str(vod_id) in est.cargar(ruta_estado)["vods"]:
        return f"analisis-v2-{vod_id}"
    return ""


def _pedidos_colgados(e, minutos=250, minutos_largo=200, tope_h=48):
    """Un /directo cuyo trabajo murió o GitHub canceló se quedaría «pedido» para siempre: se libera y se avisa. Los
    vídeos largos van de uno en uno (cola «shorts-largo»): el tiempo cuenta desde que acabó el último, y con margen
    para los que tiene delante. Con `tope_h` horas se libera en cualquier caso."""
    vods = e.get("vods") or {}

    def pedido_en(v):
        return est.fecha(v.get("pedido_en") or v.get("actualizado"))
    en_cola = sorted(((f, k) for k, v in vods.items() if largos.es_largo(k) and v.get("estado") == "pedido"
                      and (f := pedido_en(v))), key=lambda x: x[0])
    acabados = [f for k, v in vods.items() if largos.es_largo(k) and v.get("estado") != "pedido"
                and (f := est.fecha(v.get("actualizado")))]
    for vid, v in vods.items():
        if v.get("estado") == "pedido":
            pedido = desde = pedido_en(v)
            margen = minutos
            if desde and largos.es_largo(vid):
                margen = minutos_largo * (1 + sum(1 for _, k in en_cola[:[k for _, k in en_cola].index(vid)]))
                desde = max([desde] + acabados)
            if not desde or est.ahora() - desde > timedelta(minutes=margen) or \
                    est.ahora() - pedido > timedelta(hours=tope_h):
                est.marcar(v, "error", error="el trabajo de /directo no terminó")
                v.pop("pedido_en", None)
                ordenes.mandar(f"⚠️ No llegué a sacar las ideas de «{_nombre(vid, v)}». "
                               + ("Vuelve a pedirlo con /video cuando quieras." if largos.es_largo(vid)
                                  else "Vuelve a pedirlo con /directo cuando quieras."))


def _ocultos_ilegibles(e):
    """Si se cambia YT_CLIENT_SECRET, lo guardado de los vídeos en Oculto ya no se puede abrir (ni su id): se cierran y
    se avisa una vez, en vez de quedarse mudos. Sin el secreto en este paso no se puede saber: no se toca nada."""
    if not os.environ.get("YT_CLIENT_SECRET", "").strip():
        return
    cerrados = 0
    for k, v in (e.get("vods") or {}).items():
        if not largos.es_oculto(k) or v.get("motivo") == "clave":
            continue
        try:
            if v.get("oculto_enc"):
                discreto.descifrar_discreto(v["oculto_enc"])
            if not any(d.get(discreto.ILEGIBLE) for d in [v, *(v.get("ideas") or [])]):
                continue
        except (ValueError, RuntimeError):
            pass
        for c in ("siguiente", "pedido_en", "reintentos", "aviso_pendiente"):
            v.pop(c, None)
        for i in v.get("ideas") or []:
            if i.get("estado") == "en_cola":
                i.update(estado="frenada", frenada_por="clave")
            if i.get("tiktok") == "pedido":
                i.pop("tiktok")
            i.pop("reintentar_en", None)
        est.marcar(v, "error", error="no se puede abrir: cambió YT_CLIENT_SECRET", motivo="clave")
        cerrados += 1
    if cerrados:
        print(f"[largos] {cerrados} vídeo(s) en Oculto que ya no se pueden abrir (cambió YT_CLIENT_SECRET)")
        ordenes.mandar(f"⚠️ 🔧 Ha cambiado el secreto YT_CLIENT_SECRET y ya no puedo abrir lo que tenía guardado de {cerrados} "
                       "vídeo(s) en Oculto, ni saber cuáles eran. Los que te interesen, pídelos otra vez con /video y el "
                       "enlace. Lo que ya estaba subido o programado en YouTube sigue igual.")


def _nombre(clave, v):
    """El título para Telegram (el de un vídeo oculto está cifrado)."""
    if largos.es_oculto(clave):
        try:
            return largos.resolver_id_y_titulo(v)[1] or "el vídeo oculto"
        except (ValueError, RuntimeError):
            return "el vídeo oculto"
    return v.get("titulo") or clave


def _rendimiento_semanal(e, ahora=None):
    """Una vez por semana: las visitas reales de los Shorts que ha subido el bot (de 7 a 45 días), por canal, y se
    apuntan los 5 que más y los 5 que menos han funcionado (solo públicos: título y visitas). El juez los ve con
    los gustos de Juan (Gemini, 20-dic). Solo lectura: 1 unidad de cuota por canal."""
    ahora = ahora or est.ahora()
    lat = e.setdefault("latido", {})
    if (est.fecha(lat.get("rendimiento")) or ahora - timedelta(days=8)) > ahora - timedelta(days=7):
        return
    ids = {"directo": [], "principal": []}
    for k, v in (e.get("vods") or {}).items():
        for i in v.get("ideas") or []:
            if i.get("youtube") and i.get("estado") in ("subida", "programada"):
                # (con su fecha: estado.json se guarda por orden alfabético de clave, no por fecha)
                ids[ordenes.canal_de(k)].append((str(i.get("publicar_en") or v.get("actualizado") or ""), i["youtube"]))
    accesos = {"directo": youtube.token_acceso if youtube.credenciales() else None,
               "principal": largos.acceso if largos.credenciales() else None}
    rend, caduca, fallo = e.setdefault("rendimiento", {}), youtube.CADUCA_EN, False
    for canal, lista in ids.items():
        if not lista or not accesos[canal]:
            continue
        recientes = list(dict.fromkeys(vid for _, vid in sorted(lista, reverse=True)))[:150]   # los más nuevos
        try:
            datos = youtube.estadisticas(accesos[canal](), recientes)
        except Exception as ex:                     # se vuelve a probar en unas horas, no en una semana
            print(f"[rendimiento] {canal}: {type(ex).__name__}: {red.sin_urls(ex)}")
            fallo = True
            continue
        medidos = []
        for x in datos:
            f = est.fecha(x.get("publicado"))
            if x["publico"] and f and timedelta(days=7) <= ahora - f <= timedelta(days=45):
                medidos.append({"titulo": x["titulo"][:100], "visitas": x["visitas"]})
        medidos.sort(key=lambda x: -x["visitas"])
        k = min(5, len(medidos) // 2)               # mejores y peores nunca se pisan (con 6, 3 y 3)
        rend[canal] = {"fecha": est.iso(ahora), "medidos": len(medidos), "mejores": medidos[:k],
                       "peores": medidos[-k:][::-1] if k else []}
        print(f"[rendimiento] {canal}: {len(medidos)} Shorts medidos")
    youtube.CADUCA_EN = caduca                      # (que la clave del principal no tape el aviso de caducidad)
    # Si YouTube no contestó, otra vez dentro de 6 horas (antes esperaba la semana entera; Gemini, 20-dic)
    lat["rendimiento"] = est.iso(ahora - timedelta(days=7) + timedelta(hours=6) if fallo else ahora)


def _latido(e):
    """cron-job.org lanza las rondas cada 10 min; si deja de hacerlo, la ronda de respaldo de GitHub avisa."""
    lat = e.setdefault("latido", {})
    de = os.environ.get("RONDA_DE", "")
    if de == "ronda":
        ultimo = est.fecha(lat.get("cron"))
        if not ultimo or est.ahora() - ultimo >= timedelta(minutes=30) or lat.get("avisado"):
            lat["cron"] = est.iso(est.ahora())      # cada 30 min basta (aviso a los 90) y no llena la rama de commits
        if lat.pop("avisado", None):
            ordenes.mandar("✅ cron-job.org vuelve a lanzar las rondas: las órdenes se atienden otra vez en ~10 min.")
    elif de == "schedule":
        ultimo = est.fecha(lat.get("cron"))
        if ultimo and est.ahora() - ultimo > timedelta(minutes=90) and not lat.get("avisado"):
            minutos = int((est.ahora() - ultimo).total_seconds() // 60)
            ordenes.mandar(f"⚠️ cron-job.org lleva {minutos} min sin lanzar las rondas. Las órdenes pueden "
                           "tardar horas hasta que vuelva. Mira en cron-job.org si el trabajo «Shorts Directo» "
                           "da error (si es 401, el token de GitHub ha caducado).")
            lat["avisado"] = est.iso(est.ahora())


def lanzar_directo(vod_id, modo="directo", base=None, espera=0, oculto=False):
    """Lanza el trabajo «directo» (o «largo») del workflow (con el GITHUB_TOKEN del propio trabajo)."""
    token, repo = os.environ.get("GH_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not (token and repo):
        return False
    if oculto:
        largos.enmascarar(vod_id)
    # (un vídeo oculto viaja cifrado: GitHub puede enseñar las entradas de un trabajo en sus registros)
    entradas = {"modo": modo, "vod": largos.envio_oculto(vod_id) if oculto else str(vod_id)}
    if base:
        entradas["base"] = str(base)
    if espera:                                      # escalonar varios vídeos (proxy de casa, cupos de YouTube)
        entradas["espera"] = str(int(espera))
    r = red.pedir(f"https://api.github.com/repos/{repo}/actions/workflows/shorts.yml/dispatches",
                  cabeceras={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                  datos={"ref": os.environ.get("GITHUB_REF_NAME") or "main", "inputs": entradas}, timeout=30)
    etiqueta = "(oculto)" if oculto else vod_id
    print(f"[ordenes] trabajo aparte para {etiqueta}: HTTP {r.status}")
    if r.status == 204:
        return True
    return None if not r.status else False          # sin respuesta: puede que sí se lanzara


_RE_IDIOMAS_REPO = "cacharrearconjuan/cacharrear-idiomas"


def lanzar_idiomas(yt_id, idiomas="", solo_titulos=False):
    """Lanza cacharrear-idiomas en modo discreto (sin imprimir ni guardar yt_id ni la URL).
    Usa IDIOMAS_DISPATCH_TOKEN (fine-grained PAT con actions: write solo sobre cacharrear-idiomas)."""
    yt_id = str(yt_id or "").strip()
    if not youtube.es_id(yt_id):
        ordenes.mandar("Uso: /idiomas <enlace> [fr,hi] [titulos]")
        return False
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{yt_id}", flush=True)
    token = os.environ.get("IDIOMAS_DISPATCH_TOKEN", "").strip()
    if not token:
        print("[ordenes] /idiomas: falta IDIOMAS_DISPATCH_TOKEN")
        ordenes.mandar("⚠️ Falta el secreto IDIOMAS_DISPATCH_TOKEN en directo-a-shorts para lanzar idiomas.")
        return False
    entradas = {"modo": "procesar", "video": yt_id, "idiomas": str(idiomas or ""), "solo_titulos": bool(solo_titulos)}
    r = red.pedir(f"https://api.github.com/repos/{_RE_IDIOMAS_REPO}/actions/workflows/idiomas.yml/dispatches",
                  cabeceras={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                             "X-GitHub-Api-Version": "2022-11-28"},
                  datos={"ref": "main", "inputs": entradas}, timeout=30, seguir_redirecciones=False)
    print(f"[ordenes] Orden /idiomas despachada (HTTP {r.status})")
    if r.status == 204:
        alcance = "solo títulos" if solo_titulos else "completo"
        extra = f", idiomas: {idiomas}" if idiomas else ""
        ordenes.mandar(f"🌍 cacharrear-idiomas en marcha ({alcance}{extra}). "
                       "Al terminar te enviará el ZIP y las traducciones por aquí.")
        return True
    if r.status in (401, 403):
        ordenes.mandar("⚠️ IDIOMAS_DISPATCH_TOKEN ha caducado o carece del permiso "
                       "Actions: Read and write sobre cacharrear-idiomas.")
        return False
    detalle = red.sin_urls(r.error or r.texto or f"HTTP {r.status}")
    detalle = detalle.replace(token, "<token>").replace(yt_id, "(oculto)")[:160]
    ordenes.mandar(f"⚠️ No pude lanzar cacharrear-idiomas ({detalle}).")
    return False


def _aviso_proxy(ruta_estado, conf):
    """Un aviso (como mucho cada 6 h) si el proxy solo-YouTube de casa no responde."""
    if fuente.proxy() or (conf.get("fuente_directos") or "twitch") != "youtube":
        return
    e = est.cargar(ruta_estado)
    lat = e.setdefault("latido", {})
    if (est.fecha(lat.get("aviso_proxy")) or est.ahora() - timedelta(days=1)) > est.ahora() - timedelta(hours=6):
        return
    lat["aviso_proxy"] = est.iso(est.ahora())
    est.guardar(e, ruta_estado)
    ordenes.mandar("⚠️ El proxy de YouTube de casa (OMV, contenedor yt-proxy) no responde. Mientras tanto, lo de "
                   "Directo con Juan sale de Twitch y lo de Cacharrear con Juan 🔧 espera. Mira que el OMV esté "
                   "encendido y el contenedor en marcha.")


def _ajustador(programados):
    """Antes de subir: si desde el /subir se ha programado un vídeo a menos de 2 horas, el Short se mueve
    (2 horas antes del vídeo; si no cabe, 2 después) y se avisa."""
    def ajustar(e, idea, canal):
        if programados is None or not idea.get("publicar_en"):
            return
        vieja = idea["publicar_en"]
        nueva, cerca = ordenes.hora_short(e, programados, vieja, idea=idea, canal=canal)
        if nueva and est.fecha(nueva) != est.fecha(vieja):
            idea["publicar_en"] = nueva
            ordenes.mandar(f"🕓 La {idea['n']} saldrá el {ordenes.bonito(nueva)} y no el {ordenes.bonito(vieja)}: ese día "
                           f"sale el vídeo «{(cerca or {}).get('titulo', '')[:50]}» y entre los dos tiene que haber 2 horas.")
    return ajustar


def montar_ordenes(conf, ruta_estado, trabajo, registro=print):
    """Monta, revisa y sube (o programa) las ideas que Juan ha pedido con /subir, de todos los directos.
    Un vídeo que falla (p. ej. un directo que Twitch ya borró) no frena a los demás."""
    _aviso_proxy(ruta_estado, conf)
    fuente.CONEXION.update(bajado=False, bloqueado=False)
    fuente.CONEXION["pausa"] = pausa.al_acabar(ruta_estado)
    restaurado = os.environ.get("SHORTS_VOD_ANALISIS", "").strip()
    pendientes = ordenes.vods_en_cola(est.cargar(ruta_estado))
    ajustar = _ajustador(_subidas_youtube(n=50) if pendientes else None)
    for vid in pendientes:
        try:
            if largos.es_largo(vid):
                largos.montar(conf, ruta_estado, trabajo, vid, registro, fallo=_fallo_idea, ajustar=ajustar)
            elif restaurado and vid != restaurado and not est.cargar_analisis(ruta_estado, vid):
                # Su análisis (subtítulos) no viene en esta ronda: espera a la siguiente, sin contar fallo
                print(f"[ordenes] {vid}: sin su análisis en esta ronda; va en la siguiente")
            else:
                _montar_vod(conf, ruta_estado, trabajo, vid, registro, ajustar=ajustar)
        except Exception as ex:
            publico = discreto.categoria(ex) if largos.es_oculto(vid) else None
            print(f"[ordenes] {vid}: {type(ex).__name__}: {publico or red.sin_urls(ex)}")
            e = est.cargar(ruta_estado)
            _, cola = ordenes.en_cola(e, vid)
            for idea in cola:
                _fallo_idea(idea, "preparar", f"{type(ex).__name__}: {red.sin_urls(ex)[:120]}", publico=publico)
            est.guardar(e, ruta_estado)
        # Si YouTube ha frenado la conexión, lo que queda de la cola espera sin volver a preguntarle
        fuente.CONEXION["pausa"] = pausa.al_acabar(ruta_estado)
    try:                                            # los trozos que Juan ha marcado con /clip, para que los vea
        _previas_clip(conf, ruta_estado, trabajo, restaurado, registro)
    except Exception as ex:
        print(f"[clip] fallo: {type(ex).__name__}: {red.sin_urls(ex)}")
    fuente.CONEXION["pausa"] = pausa.al_acabar(ruta_estado)
    try:                                            # vídeo y texto para TikTok de lo pedido con /tiktok
        largos.paquetes_tiktok(conf, ruta_estado, trabajo, registro)
    except Exception as ex:
        print(f"[tiktok] fallo: {type(ex).__name__}: {red.sin_urls(ex)}")
    pausa.al_acabar(ruta_estado)


def _titular_clip(conf, vod, v, idea, analisis, etiqueta, registro=print):
    """El título de un /clip sin título, con lo que se ve y lo que se dice en ese trozo. Sin IA, se queda el genérico."""
    a, b = min(x[0] for x in idea["trozos"]), max(x[1] for x in idea["trozos"])
    foto = _fotogramas(conf, vod, v, (a - 3, b + 3))
    if seleccion.titular_a_mano(idea, analisis, conf, {}, foto, registro, etiqueta):
        idea.pop("sin_titulo", None)
    if seleccion.palabras_prohibidas(idea["titulo"]):
        idea["titulo"] = seleccion.PROHIBIDAS.sub("el encargo", idea["titulo"])


def _vod_de(conf, vod_id, e):
    """Los datos del directo: los de Twitch o, si ya lo borró, los apuntados en el estado."""
    v = e["vods"][vod_id]
    try:
        return _buscar_vod(conf, vod_id, e)[0]
    except Exception as ex:
        print(f"[ordenes] {vod_id}: Twitch no lo da ({type(ex).__name__}); sigo con lo apuntado")
        return {"id": vod_id, "titulo": v.get("titulo", ""), "juego": v.get("juego", ""), "creado": v.get("creado", ""),
                "segundos": v.get("segundos", 0)}


def _previas_clip(conf, ruta_estado, trabajo, restaurado="", registro=print):
    """Monta los /clip pendientes, les pone título y se los manda a Juan: él decide con /subir, como con las demás ideas."""
    os.makedirs(os.path.join(trabajo, "salida"), exist_ok=True)
    e = est.cargar(ruta_estado)
    for vod_id, idea in ordenes.clips_pendientes(e)[:3]:
        v = e["vods"][vod_id]
        largo = largos.es_largo(vod_id)             # (lo que se dice sale con Whisper del propio trozo: sin esperar caché)
        if not largo and restaurado and vod_id != restaurado and not est.cargar_analisis(ruta_estado, vod_id):
            print(f"[clip] {idea['n']}: sin los subtítulos de su directo en esta ronda; va en la siguiente")
            continue
        analisis = est.cargar_analisis(ruta_estado, vod_id) or {}
        archivo = os.path.join(trabajo, "salida", f"clip_{str(vod_id).replace(':', '_')}_{idea['n']}.mp4")
        try:
            if largo:
                largos.montar_clip(vod_id[len(largos.PREFIJO):], idea, archivo, registro, conf=conf)
            else:
                vod = _vod_de(conf, vod_id, e)
                _, perfil = perfiles.para_juego(vod.get("juego") or "", vod["titulo"])
                _alinear_youtube(conf, vod, v)
                a, b = min(x[0] for x in idea["trozos"]), max(x[1] for x in idea["trozos"])
                urls = fuente.urls(conf, vod, v, a - 3, b + 3, registro)
                if idea.get("sin_titulo"):
                    _titular_clip(conf, vod, v, idea, analisis, perfiles.etiqueta_juego(vod.get("juego") or "", perfil),
                                  registro)
                montaje.montar_trozos(urls["video"], idea["trozos"], idea["titulo"],
                                      lambda a, b: seleccion.subtitulos_para(analisis, a, b), archivo, registro)
        except Exception as ex:                     # (Twitch o YouTube caídos, ffmpeg…): se reintenta con espera
            bloqueo = fuente.es_bloqueo(ex)
            idea["previa_fallos"] = idea.get("previa_fallos", 0) + (0 if bloqueo else 1)
            idea["previa_reintentar"] = est.iso(est.ahora() + timedelta(minutes=180 if bloqueo else 30))
            print(f"[clip] {idea['n']}: {type(ex).__name__}: {red.sin_urls(ex)[:200]}")
            if idea["previa_fallos"] >= 3:
                idea["previa"] = "fallida"
                ordenes.mandar(f"⚠️ No he podido montar el clip {idea['n']} (3 intentos: {red.sin_urls(ex)[:120]}). "
                               "Pídelo otra vez con /clip en un rato.")
            elif bloqueo and not idea.get("previa_avisada") or idea["previa_fallos"] == 1 and not bloqueo:
                idea["previa_avisada"] = True
                ordenes.mandar(f"⏳ El clip {idea['n']} tendrá que esperar: " + (
                    "YouTube tiene frenada la conexión de casa" + ("" if largo else " y Twitch ya no guarda ese directo")
                    if bloqueo else
                    red.sin_urls(ex)[:120]) + f". Lo reintento sobre las {ordenes.bonito(idea['previa_reintentar'])}.")
            est.guardar(e, ruta_estado)
            continue
        # (el filtro y las cinemáticas son cosa del juego: en un tutorial, como con sus demás ideas, no se miran)
        ok, detalle = (None, "") if largo else montaje.revisar_desnudos(archivo, registro=registro)
        if not largo:
            idea["filtro"] = detalle
        if ok is False:
            idea["estado"], idea["frenada_por"] = "frenada", "filtro"
        cine = [] if largo else seleccion.cinematicas(analisis, idea["trozos"])
        aviso = (f"\n⚠️ Filtro de desnudos: {detalle}. Si está bien: /forzar {idea['n']}" if ok is False else "") + (
            "\n🎬 Parece que lleva cinemática en " + ", ".join(f"{ordenes.hms(x)}-{ordenes.hms(y)}" for x, y in cine[:3])
            + ": Rockstar no deja publicarlas, mejor quita ese trozo." if cine else "")
        idea["previa"] = "mandada"
        for k in ("previa_fallos", "previa_reintentar", "previa_avisada"):
            idea.pop(k, None)
        est.guardar(e, ruta_estado)
        texto = (f"✂️ {'🔧 ' if largo else ''}{idea['n']}. {idea['titulo']} ({ordenes.duracion_idea(idea):.0f} s){aviso}\n"
                 f"/subir {idea['n']} mañana 19:00 · /titulo {idea['n']} Otro título · /no {idea['n']}")
        if not ordenes.mandar_video(archivo, texto):
            ordenes.mandar(texto + "\n(No he podido mandarte el vídeo; el clip está listo igual.)")


CUOTA_AVISADA = {"hasta": ""}                       # (en este trabajo: un aviso para toda la cola, no uno por idea)


def _fallo_idea(idea, que, detalle, publico=None):
    """Un fallo al montar o subir: se reintenta con espera (30, 60 min) y a la 3.ª se para. Si es la cuota diaria de
    YouTube, no cuenta como fallo: se reintenta cuando vuelve (a las 9:05).
    Así un YouTube caído no gasta cuota ni manda un aviso cada 10 minutos. `publico`: lo que se apunta en el estado
    en vez del detalle (la categoría del fallo, si el vídeo está en Oculto)."""
    detalle = red.sin_urls(detalle)                 # sin direcciones de googlevideo (llevan la IP de casa)
    if youtube.sin_cuota(detalle):
        hasta = est.iso(youtube.vuelta_cuota())
        # («esperaba»: si mientras se le pasa la hora, se devuelve en vez de publicarla en el momento)
        idea.update(error="cuota diaria de YouTube agotada", reintentar_en=hasta, esperaba=True)
        if CUOTA_AVISADA["hasta"] != hasta:
            CUOTA_AVISADA["hasta"] = hasta
            ordenes.mandar(f"⏳ YouTube no me deja hacer más por hoy (cuota diaria agotada). La {idea['n']} y lo demás que "
                           f"haya en la cola lo reintento yo solo el {ordenes.bonito(hasta)}.")
        return
    idea["error"] = f"{que}: {publico or detalle}"[:200]
    idea["fallos"] = idea.get("fallos", 0) + 1
    if idea["fallos"] >= 3:
        idea["estado"], idea["frenada_por"] = "frenada", "fallos"
        idea.pop("reintentar_en", None)
        ordenes.mandar(f"⚠️ La {idea['n']} «{idea['titulo']}» ha fallado 3 veces ({que}: {detalle}). La dejo parada; "
                       f"cuando quieras, pídela otra vez con /subir {idea['n']} y la hora.")
    else:
        idea["reintentar_en"] = est.iso(est.ahora() + timedelta(minutes=30 * idea["fallos"]))
        if idea["fallos"] == 1:
            ordenes.mandar(f"⚠️ No pude {que} la {idea['n']} ({detalle}). Lo reintento en 30 min.")


def _montar_vod(conf, ruta_estado, trabajo, vod_id, registro=print, ajustar=None):
    from . import vision
    e = est.cargar(ruta_estado)
    vod_id, cola = ordenes.en_cola(e, vod_id)
    if not cola:
        return
    os.makedirs(os.path.join(trabajo, "salida"), exist_ok=True)
    v = e["vods"][vod_id]
    try:
        vod, _ = _buscar_vod(conf, vod_id, e)
    except Exception as ex:                         # Twitch ya no lo tiene (7 días): con lo apuntado basta
        print(f"[ordenes] {vod_id}: Twitch no lo da ({type(ex).__name__}); sigo con lo apuntado")
        vod = {"id": vod_id, "titulo": v.get("titulo", ""), "juego": v.get("juego", ""),
               "creado": v.get("creado", ""), "segundos": v.get("segundos", 0)}
    clave, perfil = perfiles.para_juego(vod["juego"], vod["titulo"])
    etiqueta = perfiles.etiqueta_juego(vod["juego"], perfil)
    tags = perfiles.hashtags(vod["juego"], perfil)
    analisis = est.cargar_analisis(ruta_estado, vod_id) or {}
    try:
        acceso = youtube.token_acceso()
        youtube.comprobar_canal(acceso, conf["youtube_canal"])
        ya_subidos = youtube.subidas_recientes(acceso, solo_publicos=True)
    except youtube.FalloYouTube as ex:
        for idea in cola:
            _fallo_idea(idea, "subir (YouTube)", ex)
        est.guardar(e, ruta_estado)
        return
    _alinear_youtube(conf, vod, v, acceso)
    for idea in cola:
        if largos._hora_pasada(idea):
            largos._devolver(idea, f"su hora ({ordenes.bonito(idea['publicar_en'])}) pasó mientras esperaba. Pídela otra "
                                   f"vez con /subir {idea['n']} y la hora nueva.", marca="")
            est.guardar(e, ruta_estado)
            continue
        if largos._sin_margen(idea):
            largos._devolver(idea, largos.MOTIVO_MARGEN.format(n=idea["n"]), marca="")
            est.guardar(e, ruta_estado)
            continue
        if idea.get("sin_titulo"):                  # un /clip pedido con /subir antes de enseñárselo
            with contextlib.suppress(Exception):    # (si no se puede, sale el genérico; el montaje dirá si hay bloqueo)
                _titular_clip(conf, vod, v, idea, analisis, etiqueta, registro)
        if seleccion.palabras_prohibidas(idea["titulo"]):      # antes de bajar nada
            idea["estado"], idea["frenada_por"] = "frenada", "titulo"
            ordenes.mandar(f"⚠️ La {idea['n']} lleva «{seleccion.palabras_prohibidas(idea['titulo'])}» en el título "
                           f"y no la subo. Cámbialo con /titulo {idea['n']} Nuevo título y vuelve a pedirla.")
            est.guardar(e, ruta_estado)
            continue
        archivo = os.path.join(trabajo, "salida", f"idea_{vod_id}_{idea['n']}.mp4")
        try:
            a, b = min(x[0] for x in idea["trozos"]), max(x[1] for x in idea["trozos"])
            urls = fuente.urls(conf, vod, v, a - 3, b + 3, registro)   # solo ese tramo, en 1080p
            montaje.montar_trozos(urls["video"], idea["trozos"], idea["titulo"],
                                  lambda a, b: seleccion.subtitulos_para(analisis, a, b), archivo, registro)
        except Exception as ex:                     # (Twitch o YouTube caídos, ffmpeg…): se reintenta con espera
            if fuente.es_bloqueo(ex):               # es la conexión, no la idea: espera la cola entera (pausa.py)
                for i in cola:
                    if i.get("estado") == "en_cola":
                        i.setdefault("limitada_desde", est.iso(est.ahora()))
                est.guardar(e, ruta_estado)
                return
            _fallo_idea(idea, "montar", ex)
            est.guardar(e, ruta_estado)
            continue
        try:                                        # lo que se ve de verdad en el Short montado
            fotos = vision.fotogramas_video(archivo)
            vista = vision.mirar(fotos, conf, lambda *_: None, pregunta=vision.COMPROBAR) if fotos else None
            idea["se_ve"] = vista["descripcion"] if vista else ""
        except Exception:  # la comprobación no frena la subida
            idea["se_ve"] = ""
        ok, detalle = montaje.revisar_desnudos(archivo, registro=registro)
        idea["filtro"] = detalle
        if ok is False and not idea.get("revisado_a_mano"):
            idea["estado"], idea["frenada_por"] = "frenada", "filtro"
            ordenes.mandar(f"⚠️ La {idea['n']} «{idea['titulo']}» la ha frenado el filtro de desnudos: {detalle}.\n"
                           f"Mírala: {ordenes.enlace(vod_id, idea['inicio'], v)}\n"
                           f"Si está bien, escribe /forzar {idea['n']}")
            est.guardar(e, ruta_estado)
            continue
        if ok is None:
            _fallo_idea(idea, "pasar el filtro de desnudos a", detalle)
            est.guardar(e, ruta_estado)
            continue
        if ajustar and not idea.get("subiendo_desde"):
            ajustar(e, idea, "directo")             # si se programó un vídeo cerca después del /subir
        m = dict(idea, por_que="elegido por Juan")
        meta = youtube.metadatos(_titulo_youtube(m, etiqueta), _descripcion(m, vod, v, conf, etiqueta, tags),
                                 [etiqueta, vod["juego"], "Directo con Juan", "gameplay en español"],
                                 privacidad="public", publicar_en=idea.get("publicar_en"))
        empezada = False
        try:
            token = youtube.token_acceso()
            titulo = meta["snippet"]["title"]
            # Si un intento anterior se cortó después de que YouTube recibiera el vídeo (programado = privado
            # hasta su hora), se reaprovecha en vez de subirlo dos veces
            vid = ya_subidos.get(titulo) or (idea.get("subiendo_desde")
                                             and youtube.subida_previa(token, titulo, idea["subiendo_desde"]))
            if not vid:
                empezada = True
                idea["subiendo_desde"] = est.iso(est.ahora() - timedelta(minutes=2))
                est.guardar(e, ruta_estado)
                vid = youtube.subir(token, archivo, meta)
        except youtube.FalloYouTube as ex:
            if empezada and youtube.sin_cuota(ex):  # (ni llegó a empezar: no hay nada que buscar luego en YouTube)
                idea.pop("subiendo_desde", None)
            _fallo_idea(idea, "subir", ex)
            est.guardar(e, ruta_estado)
            continue
        idea.update(youtube=vid, estado="programada" if idea.get("publicar_en") else "subida")
        idea.pop("frenada_por", None)
        for k in ("error", "fallos", "reintentar_en", "subiendo_desde", "esperaba", "limitada_desde"):
            idea.pop(k, None)
        ordenes.apuntar_subida(e, idea)
        est.guardar(e, ruta_estado)
        cuando = ordenes.bonito(idea.get("publicar_en"))
        ordenes.mandar(f"{'📅' if idea.get('publicar_en') else '✅'} {idea['n']}. «{idea['titulo']}»\n"
                       f"https://youtu.be/{vid}\n"
                       + (f"Sale el {cuando} (hora de España)." if idea.get("publicar_en") else "Ya es público.")
                       + (f"\n👁 {idea['se_ve'][:200]}" if idea.get("se_ve") else ""))
    est.guardar(e, ruta_estado)


# --- procesar --------------------------------------------------------------------------

def _alinear_youtube(conf, vod, v, acceso=None):
    """Busca el vídeo de YouTube del mismo directo y el desfase con Twitch (una vez por directo). Un directo
    que solo está en YouTube («ytd-…») ya va en tiempos de YouTube: desfase 0."""
    yid = youtube.id_directo(vod["id"])
    if yid:
        v["yt_tramos"] = [[yid, 0.0, int(vod.get("segundos") or v.get("segundos") or 0)]]
        v["yt_directo"] = yid
        return
    if v.get("yt_tramos"):
        return
    try:
        videos = youtube.videos_del_canal(conf["youtube_canal"])      # RSS: lo último, sin gastar cuota
        acceso = acceso or youtube.token_acceso()
        if not youtube.buscar_directo(vod["titulo"], vod["creado"], videos):
            # La RSS solo trae las 15 últimas subidas (y los Shorts la llenan): los directos viejos, por la API
            videos = youtube.directos_del_canal(acceso)
            if v.get("yt_directo") and not youtube.buscar_directo(vod["titulo"], vod["creado"], videos):
                videos = [{"id": v["yt_directo"], "titulo": vod["titulo"], "publicado": vod["creado"]}]
        tramos = youtube.alinear_directo(acceso, vod["titulo"], vod["creado"], videos)
    except Exception as ex:                         # sin el enlace exacto, el Short se sube igual
        print(f"[youtube] no pude alinear el directo: {type(ex).__name__}")
        tramos = []
        if not v.get("yt_directo"):
            v["yt_directo"] = youtube.buscar_directo(vod["titulo"], vod["creado"],
                                                     youtube.videos_del_canal(conf["youtube_canal"]))
    if tramos:
        v["yt_tramos"] = [list(x) for x in tramos]
        v["yt_directo"] = tramos[0][0]
        print("[youtube] directo en YouTube: " + ", ".join(
            f"{x[0]} (desfase {x[1]:+.0f} s)" if x[1] is not None else x[0] for x in tramos))


def enlace_momento(v, t, antes=2):
    """(texto, url) del directo de YouTube en el segundo t de Twitch (2 s antes, para no perder el inicio)."""
    vid, ty = youtube.enlace_en_directo([tuple(x) for x in v.get("yt_tramos") or []], t)
    vid = vid or v.get("yt_directo")
    if not vid:
        return None, None
    if ty is None:
        return None, f"https://www.youtube.com/watch?v={vid}"
    ty = max(0, ty - antes)
    return ordenes.hms(ty), f"https://youtu.be/{vid}?t={ty}"


def _descripcion(m, vod, v, conf, etiqueta, tags):
    lineas = [m.get("gancho") or m["titulo"], ""]
    minuto, url = enlace_momento(v, m["inicio"])
    if url and minuto:
        lineas.append(f"🔴 Míralo en el directo completo (minuto {minuto}): {url}")
    elif url:
        lineas.append(f"🔴 Directo completo: {url}")
    else:
        lineas.append(f"🔴 Directos completos: https://www.youtube.com/{conf['youtube_handle']}/streams")
    lineas.append(f"🎮 {etiqueta}" + (f" · {vod['titulo']}" if vod.get("titulo") else ""))
    lineas.append(f"📺 Más directos: https://www.youtube.com/{conf['youtube_handle']}?sub_confirmation=1")
    lineas += ["", " ".join(["#Shorts"] + tags)]
    return "\n".join(lineas)


def _titulo_youtube(m, etiqueta):
    t = m["titulo"].strip()
    if etiqueta and etiqueta.lower() not in t.lower() and len(t) + len(etiqueta) + 3 <= 95:
        t = f"{t} | {etiqueta}"
    return t[:100]


def _pisa(m, otros, separacion):
    return any(not (m["fin"] + separacion <= o["inicio"] or o["fin"] + separacion <= m["inicio"]) for o in otros)


def _analisis_escaso(a):
    """¿Análisis guardado con muy pocos fotogramas (menos de uno cada 3 s)? Le pasó al #16 el 19-dic: sacado
    de YouTube con un fotograma cada 6 s, se descartaron todos los momentos. Se repite en vez de reutilizarlo."""
    return bool(a) and isinstance(a.get("fotogramas"), int) and a["fotogramas"] < (a.get("duracion") or 0) / 3


def texto_sin_momentos(vod, informe):
    """Aviso de que un directo se quedó sin ideas (antes no se decía nada y parecía que no había terminado)."""
    motivos = [x.get("motivo") or "" for x in informe or [] if "descartado" in x]
    sin_partida = [m for m in motivos if m.startswith(("no hay partida seguida", "sin datos de partida"))]
    texto = (f"😕 He mirado «{vod.get('titulo') or vod.get('id')}» entero y no he encontrado ningún momento que "
             "valga para un Short, así que esta vez no hay ideas.")
    if len(motivos) >= 5 and len(sin_partida) >= 0.8 * len(motivos):
        texto += (f" Ojo: descarté los {len(motivos)} que vi por no encontrar partida seguida, y eso suele ser un "
                  "fallo al analizar el vídeo, no del directo.")
    return texto + AYUDA_CLIP


AYUDA_CLIP = "\n✂️ Si recuerdas un momento bueno, dime el minuto y lo monto: /clip 24 2:11:30 2:14:10 (el 24 es el #24)."


def _ideas_nuevas(previas, momentos, maximo=7):
    """Las ideas de `momentos` que no pisan una ya propuesta, con los números que siguen. Una propuesta que se cortaba
    antes del final deja sitio a la misma escena ya con su final (26-dic); lo que Juan descartó o subió no se repite.
    Una frenada por el filtro solo tapa su propia escena: la 6 del #13 dejó fuera un robo de coche por 16 s comunes."""
    def ocupa(i, m):
        comun = min(i["fin"], m["fin"]) - max(i["inicio"], m["inicio"])
        return comun > (0.5 * (m["fin"] - m["inicio"]) if i.get("estado") == "frenada" else 0)

    def cortada(i):
        return bool(i.get("sin_final")) and i.get("estado") in ("propuesta", "frenada")
    nuevos = [m for m in momentos if not any(ocupa(i, m) and not (cortada(i) and seleccion.con_final(m)) for i in previas)]
    nuevas = ordenes.crear_ideas(nuevos, maximo)
    base = max((i["n"] for i in previas), default=0)
    for idea in nuevas:
        idea["n"] += base
        for i in previas:
            if cortada(i) and ocupa(i, idea):
                i["estado"], i["motivo"] = "descartada", f"la cambia la {idea['n']}, que ya tiene final"
    return nuevas


def _fotogramas(conf, vod, v, tramo=()):
    """Función t -> fotograma del directo (para mirar la imagen antes de poner título). Lleva `foto.oir(a, b)`:
    lo que se oye entre a y b, con Whisper (Groq, gratis), o "" si no se puede. `tramo`: (desde, hasta), para no bajar el
    directo entero si solo se mira un trozo."""
    urls = {}

    def cargar():
        if "lista" not in urls:                     # la lista se lee una vez, no en cada fotograma
            urls.update(fuente.urls(conf, vod, v, *tramo))
            urls["lista"] = hls.cargar(urls["video"])

    def foto(t):
        try:
            from . import vision  # noqa: WPS433
            cargar()
            return vision.fotograma(urls["lista"], t)
        except Exception:  # sin red, sin cv2…: se titula sin imagen
            return None

    def oir(a, b):
        # La voz de Juan (y la del juego) del clip: el juez y el título oyen sus risas, sustos y comentarios.
        # Solo el audio de ese trozo, en MP3 mono de 32 kbit/s (Gemini, 20-dic). Nunca frena nada
        carpeta = tempfile.mkdtemp(prefix="voz_")
        try:
            cargar()
            if "lista_audio" not in urls:
                urls["lista_audio"] = hls.cargar(urls.get("audio") or urls["video"])
            ruta, mp3 = os.path.join(carpeta, "a.m3u8"), os.path.join(carpeta, "clip.mp3")
            base = urls["lista_audio"].escribir(a, b + 1, ruta)
            p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *hls.ENTRADA,
                                "-i", ruta, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", mp3],
                               capture_output=True, text=True, timeout=300, env=red.entorno_minimo())
            if p.returncode or not os.path.exists(mp3):
                return ""
            frases = largos.transcribir(mp3, carpeta, lambda *_: None, comprobar_voz=False, limite=time.time() + 45)
            return " ".join(t for t0, t1, t in frases if t1 > a - base and t0 < b - base)
        except largos.CupoWhisper:                  # sin cupo de Groq: no se pide más, se sigue sin voz
            oir.sin_cupo = True
            return ""
        except Exception:  # sin Whisper, el juez juzga como antes
            return ""
        finally:
            shutil.rmtree(carpeta, ignore_errors=True)
    foto.oir = oir
    return foto


def procesar(conf, ruta_estado, vod_id, trabajo, modo="ronda", subir_privado=False, registro=print, solo="",
             subir_publico=False):
    """modo «ronda»: estado real; las ideas van a Telegram y nada se sube sin un /subir de Juan (el modo que
    subía solo, con PUBLICAR=si, se quitó el 20-dic).
    modo «prueba»: estado de usar y tirar; los Shorts se quedan como artefacto, o se suben en privado o en
    público solo si quien lanza la prueba lo pide."""
    os.makedirs(os.path.join(trabajo, "salida"), exist_ok=True)
    if modo == "ronda":
        _aviso_proxy(ruta_estado, conf)
    e = est.cargar(ruta_estado)
    modo_ideas = modo == "ronda"
    vod, _ = _buscar_vod(conf, vod_id, e)
    clave, perfil = perfiles.para_juego(vod["juego"], vod["titulo"])
    etiqueta = perfiles.etiqueta_juego(vod["juego"], perfil)
    v = est.entrada(e, vod)
    registro(f"[procesar] {vod['id']} «{vod['titulo']}» · {vod['juego']} · {vod['segundos'] // 60} min · "
             f"perfil: {clave or 'genérico'}")

    def guardar():
        if modo == "ronda":
            est.podar(e, ruta_estado)
        est.guardar(e, ruta_estado)

    # 1. Análisis (se guarda para no repetirlo)
    analisis = est.cargar_analisis(ruta_estado, vod_id)
    if _analisis_escaso(analisis):
        registro(f"[procesar] el análisis guardado tiene pocos fotogramas ({analisis.get('fotogramas')} en "
                 f"{(analisis.get('duracion') or 0) / 60:.0f} min): lo repito")
        analisis = None
        for k in ("momentos", "reserva"):
            v.pop(k, None)
    if analisis:
        registro("[procesar] análisis guardado de otra vez")
    else:
        from . import senales
        _alinear_youtube(conf, vod, v)
        try:
            urls = fuente.urls(conf, vod, v, registro=registro)
        except fuente.FalloFuente as ex:
            if not youtube.id_directo(vod_id):
                raise
            # Directo que Twitch ya borró: sin YouTube no hay de dónde sacarlo. Se avisa claro y no se repite.
            est.marcar(v, "error", error=f"YouTube: {ex}"[:300])
            guardar()
            ordenes.mandar(f"⚠️ No pude bajar «{vod['titulo']}» de YouTube: {ex}. "
                           + ("Si la restricción la pusiste tú, quítala en YouTube Studio y vuelve a pedirlo."
                              if "edad" in str(ex) else
                              "Mira que el OMV y el contenedor yt-proxy estén en marcha y vuelve a pedirlo con /directo."
                              if not fuente.proxy() else "Vuelve a pedirlo con /directo en un rato."))
            return v
        registro(f"[procesar] vídeo de {urls['fuente']}")
        analisis = senales.analizar(urls["video"], urls["audio"], vod["segundos"], perfil, registro,
                                     oir_golpes=bool((conf.get("golpes") or {}).get("activo")))
        analisis["perfil"] = clave
        est.guardar_analisis(ruta_estado, vod_id, analisis)
        est.marcar(v, "analizado")
        guardar()
    linea = seleccion.Linea(analisis)
    with open(os.path.join(trabajo, "salida", "linea_de_tiempo.txt"), "w", encoding="utf-8") as f:
        f.write(linea.texto(0, analisis["duracion"] + 1))

    # 2. Momentos
    informe = None
    if v.get("momentos") is None:
        try:
            ultimo_intento = v["intentos"] >= conf.get("max_intentos", 8)
            fotograma = _fotogramas(conf, vod, v)
            # Glosario: los de config.json más los que Juan enseña con /personaje
            conf_sel = dict(conf, personajes={**(conf.get("personajes") or {}), **(e.get("personajes") or {})})
            if modo_ideas:
                conf_sel["shorts_por_directo"] = conf.get("ideas_por_directo", 7)
                # (nunca menos de 2 por cada media hora del directo: seleccion.a_revisar)
                bloques = int(max(0, analisis["duracion"] - 1) // seleccion.BLOQUE_S) + 1
                conf_sel["vision"] = dict(conf.get("vision") or {}, max_revisiones=max(
                    (conf.get("vision") or {}).get("max_revisiones", 20), conf.get("ideas_por_directo", 7) + 5, 2 * bloques))
            ctx = {}
            elegidos, reserva, informe = seleccion.elegir_momentos(
                vod, analisis, perfil, etiqueta, conf_sel, ctx, registro, cobertura=0.01 if ultimo_intento else None,
                fotograma=fotograma, gustos=ordenes.texto_gustos(e))
        except ia.FalloIA as ex:
            if v["intentos"] >= conf.get("max_intentos", 8):
                est.marcar(v, "error", error=f"IA: {ex}"[:300])
                ordenes.mandar(f"⚠️ Shorts: ninguna IA respondió para «{vod['titulo']}» tras {v['intentos']} intentos")
            else:
                est.marcar(v, "pendiente_ia", error=f"IA: {ex}"[:300])
                est.reintento_en(v, conf.get("reintento_ia_min", 45))
            guardar()
            registro(f"[procesar] sin IA ({ex}); se reintenta más tarde")
            return v
        v["momentos"], v["reserva"], v["resumen"] = elegidos, reserva, ctx.get("resumen")
        with open(os.path.join(trabajo, "salida", "informe.json"), "w", encoding="utf-8") as f:
            json.dump({"elegidos": elegidos, "reserva": reserva, "descartes": informe}, f, ensure_ascii=False, indent=1)
        est.marcar(v, "elegido")
        guardar()
    if not v["momentos"]:
        est.marcar(v, "sin_momentos")
        guardar()
        registro("[procesar] la IA no vio ningún momento que valga la pena")
        if modo == "ronda" and informe is not None:        # (una vez: solo cuando se acaban de elegir)
            ordenes.mandar("\n\n".join(x for x in (texto_sin_momentos(vod, informe),
                                                   seleccion.texto_resumen(v.get("resumen"))) if x))
        return v

    if modo_ideas:
        # Ideas para Juan por Telegram: él decide cuáles se suben y cuándo (/subir, /no…)
        # Si ya había ideas de este directo (se pidió otra vez con /directo), se quedan con su número
        # y las nuevas siguen la cuenta (6, 7…), sin repetir momentos ya propuestos.
        previas = v.get("ideas") or []
        nuevas = _ideas_nuevas(previas, v["momentos"], conf.get("ideas_por_directo", 7))
        v["ideas"] = previas + nuevas
        for idea in nuevas:
            if seleccion.palabras_prohibidas(idea["titulo"]):
                idea["titulo"] = seleccion.PROHIBIDAS.sub("el encargo", idea["titulo"])
        e["ideas_vod"] = vod_id
        est.marcar(v, "ideas")
        v.pop("siguiente", None)
        guardar()
        registro(f"[ideas] {len(nuevas)} ideas para Telegram")
        if not nuevas:
            ordenes.mandar(f"🤷 En «{vod['titulo']}» no encuentro momentos nuevos que no te haya propuesto ya.")
            guardar()
            return v
        ordenes.mandar(ordenes.mensaje_ideas(vod_id, vod["titulo"], nuevas, v, seleccion.texto_resumen(v.get("resumen"))))
        try:
            urls = fuente.urls(conf, vod, v, registro=registro)
        except Exception as ex:                     # las ideas ya han llegado: van sin vídeos de muestra
            registro(f"[ideas] sin vídeos de muestra: {type(ex).__name__}: {red.sin_urls(ex)}")
            ordenes.mandar(f"(No he podido montar los vídeos de muestra: {red.sin_urls(ex)[:120]}. "
                           "Las ideas valen igual: /subir las monta.)")
            guardar()
            return v
        for idea in nuevas:
            archivo = os.path.join(trabajo, "salida", f"idea_{vod_id}_{idea['n']}.mp4")
            try:
                montaje.montar_trozos(urls["video"], idea["trozos"], idea["titulo"],
                                      lambda a, b: seleccion.subtitulos_para(analisis, a, b), archivo, registro)
            except montaje.FalloMontaje as ex:
                registro(f"[ideas] {idea['n']}: no se pudo montar ({ex})")
                continue
            ok, detalle = montaje.revisar_desnudos(archivo, registro=registro)
            idea["filtro"] = detalle
            # Solo un aviso de verdad (ok False) se puede saltar con /forzar; si el filtro no pudo mirar (None),
            # se dice, y al subir se vuelve a pasar (auditoría del 20-dic)
            aviso = ("" if ok else f"\n⚠️ Filtro de desnudos: {detalle}. Si está bien: /forzar {idea['n']}"
                     if ok is False else f"\n(El filtro de desnudos no ha podido mirarla: {detalle}. "
                                         "Se vuelve a pasar al subirla.)")
            if ok is False:
                idea["estado"], idea["frenada_por"] = "frenada", "filtro"
            dur = sum(b - a for a, b in idea["trozos"])
            ordenes.mandar_video(archivo, f"{idea['n']}. {idea['titulo']} ({dur:.0f} s){aviso}\n"
                                          f"/subir {idea['n']} hoy 19:00 · /no {idea['n']} motivo",
                                 botones=ordenes.teclado(vod_id, idea["n"]))
        guardar()
        return v

    if solo:                                        # prueba: solo un tipo de Short (p. ej. la racha)
        v["momentos"] = [m for m in v["momentos"] + (v.get("reserva") or []) if m.get("tipo") == solo][:1]
        v["reserva"] = []
        registro(f"[procesar] solo «{solo}»: " + (", ".join(f"«{m['titulo']}»" for m in v["momentos"]) or "ninguno"))
        if not v["momentos"]:
            est.marcar(v, "sin_momentos")
            guardar()
            return v

    # 3. El mismo directo en YouTube (para enlazarlo en la descripción, al segundo)
    _alinear_youtube(conf, vod, v)

    # 4. Montaje, filtro y subida (solo en una prueba lanzada a mano)
    publico = subir_publico                         # prueba publicada a mano (lo pidió Juan)
    privado = subir_privado and not publico
    ya_subidos = {}
    if privado or publico:
        try:
            acceso = youtube.token_acceso()
            registro(f"[youtube] subo al canal «{youtube.comprobar_canal(acceso, conf['youtube_canal'])}»")
        except youtube.FalloYouTube as ex:          # token caducado, canal equivocado…: no se sube nada
            registro(f"[youtube] {ex}")
            v["error"] = f"YouTube: {ex}"[:300]
            return v
        try:
            ya_subidos = youtube.subidas_recientes(acceso, solo_publicos=publico)
        except youtube.FalloYouTube as ex:
            registro(f"[youtube] no pude mirar las subidas recientes ({ex}); sigo")
    tags = perfiles.hashtags(vod["juego"], perfil)
    i = 0
    while i < len(v["momentos"]):
        m = v["momentos"][i]
        i += 1
        if m.get("youtube") or m.get("descartado"):
            continue
        archivo = os.path.join(trabajo, "salida", f"short_{vod_id}_{i}.mp4")
        trozos = m.get("trozos") or [[m["inicio"], m["fin"]]]
        try:
            urls = fuente.urls(conf, vod, v, min(x[0] for x in trozos) - 3, max(x[1] for x in trozos) + 3, registro)
            montaje.montar_trozos(urls["video"], trozos, m["titulo"],
                                  lambda a, b: seleccion.subtitulos_para(analisis, a, b), archivo, registro)
        except montaje.FalloMontaje as ex:
            m["error"] = f"montaje: {ex}"[:200]
            continue
        try:                                        # lo que se ve de verdad en el Short ya montado
            from . import vision
            fotos = vision.fotogramas_video(archivo)
            v_ = vision.mirar(fotos, conf, lambda *_: None, pregunta=vision.COMPROBAR) if fotos else None
            m["se_ve"] = v_["descripcion"] if v_ else ""
            registro(f"[comprobar] «{m['titulo']}» → se ve: {m['se_ve'] or '(sin visión)'}")
        except Exception as ex:  # la comprobación no frena el montaje
            registro(f"[comprobar] no se pudo ({type(ex).__name__})")
        ok, detalle = montaje.revisar_desnudos(archivo, registro=registro)
        m["filtro"] = detalle
        registro(f"[filtro] {seleccion.hms(m['inicio'])}: {detalle}")
        if ok is False and m.get("revisado_a_mano"):
            # Juan lo ha visto y ha pedido subirlo: el aviso queda apuntado, pero no lo frena
            registro(f"[filtro] {seleccion.hms(m['inicio'])}: revisado a mano y aprobado; sigue adelante")
            ok = True
        if ok is False:
            m["descartado"] = detalle
            otros = [x for x in v["momentos"] if not x.get("descartado")]
            for r in list(v.get("reserva") or []):
                if not _pisa(r, otros, conf.get("separacion", 150)):
                    v["reserva"].remove(r)
                    v["momentos"].append(r)
                    registro(f"[filtro] lo cambio por {seleccion.hms(r['inicio'])} «{r['titulo']}»")
                    break
            continue
        if not (privado or publico):
            continue
        if ok is None:
            m["error"] = "sin filtro de desnudos: no se publica"
            continue
        cuando = m.get("publicar_en")              # fecha elegida a mano (Shorts manuales)
        meta = youtube.metadatos(_titulo_youtube(m, etiqueta), _descripcion(m, vod, v, conf, etiqueta, tags),
                                 [etiqueta, vod["juego"], "Directo con Juan", "gameplay en español"],
                                 privacidad="private" if privado else "public", publicar_en=cuando)
        previo = ya_subidos.get(meta["snippet"]["title"])
        if previo:
            # Una ejecución anterior lo subió y se cortó antes de guardarlo: no se sube otra vez.
            m["youtube"], m["publica"] = previo, cuando or est.iso(est.ahora())
            m.pop("error", None)
            registro(f"[youtube] ya estaba subido: https://youtu.be/{previo}")
            guardar()
            continue
        try:
            acceso = youtube.token_acceso()          # dura 1 h: uno nuevo para cada subida
            m["youtube"] = youtube.subir(acceso, archivo, meta)
            ya_subidos[meta["snippet"]["title"]] = m["youtube"]
        except youtube.FalloYouTube as ex:
            m["error"] = f"subida: {ex}"[:200]
            registro(f"[youtube] {ex}")
            continue
        m.pop("error", None)
        m["publica"] = cuando or est.iso(est.ahora())
        registro(f"[youtube] subido https://youtu.be/{m['youtube']} "
                 + ("(privado: solo lo ves tú)" if privado else f"(público desde {m['publica']})"))
        guardar()

    # 5. Cierre
    if not [m for m in v["momentos"] if not m.get("descartado")]:
        # El filtro los descartó todos y no quedaba reserva
        est.marcar(v, "sin_momentos", error="el filtro descartó todos los momentos")
        v.pop("siguiente", None)
        registro("[procesar] el filtro descartó todos los momentos y no queda reserva")
    guardar()
    return v


# --- prueba y diagnóstico ---------------------------------------------------------------

def explorar(conf, vod_id, trabajo, paso=60, desde=300, minutos=""):
    """«Ver» el directo minuto a minuto: 4 fotogramas por minuto que mira un modelo con visión (Z.ai
    primero, para no gastar el cupo de super-ia de los radares), más el tipo de imagen y una frase de
    los subtítulos. Sirve para proponer ideas de Shorts a mano. Deja el resultado en el registro."""
    from . import senales, vision
    vod, _ = _buscar_vod(conf, vod_id)
    clave, perfil = perfiles.para_juego(vod["juego"], vod["titulo"])
    urls = twitch.urls_hls(vod_id)
    print(f"[explorar] {vod['id']} «{vod['titulo']}»")
    analisis = senales.analizar(urls["video"], urls["audio"], vod["segundos"], perfil, print)
    linea = analisis.get("linea_hud") or ""
    for f in analisis.get("fallos") or []:
        print(f"[explorar] pantalla roja en {seleccion.hms(f)}")
    caidos, filas = set(), []
    lista = [seleccion.leer_tiempo(x) for x in minutos.split(",") if x.strip()] if minutos else []
    tiempos = [int(x) for x in lista if x is not None] or range(desde, int(analisis["duracion"]) - 30, paso)
    avisos = lambda x: print(x) if ("no sirvió" in x or "cupo" in x or "no hay ningún" in x) else None  # noqa: E731
    for t in tiempos:
        trozo = linea[t:t + paso]
        tipo = "P" if trozo.count("1") > 0.6 * len(trozo) else "C" if trozo.count("0") > 0.6 * len(trozo) else "PC"
        subs = seleccion.subtitulos_para(analisis, t, t + paso)
        frase = subs[0]["texto"][:70] if subs else ""
        fotos = vision.fotogramas_tramo(urls["video"], t, paso)
        v = vision.mirar(fotos, conf, avisos, caidos, pregunta=vision.EXPLORAR, preferir="zai") if fotos else None
        d = (v["descripcion"] + f" [{v['modelo'].split('/')[0]}]") if v else "(sin visión)"
        e, a = (v or {}).get("especial"), (v or {}).get("accion")
        filas.append((t, tipo, e, a, d, frase))
        print(f"[explorar] {seleccion.hms(t)} {tipo:2} especial {e if e is not None else '-'} acción "
              f"{a if a is not None else '-'} | {d}" + (f" | «{frase}»" if frase else ""))
    print("[explorar] lo más especial:")
    for t, tipo, e, a, d, frase in sorted(filas, key=lambda x: -(x[2] or 0))[:15]:
        print(f"[explorar] ★ {seleccion.hms(t)} {tipo} especial {e} acción {a} | {d}")


def prueba(conf, vod_id, trabajo, subir_privado=False, momento="", solo="", subir_publico=False):
    """Como una ronda, con un estado de usar y tirar. Con `momento` («1:23:00») no se llama a la IA:
    se monta un Short de 40 s desde ahí, para probar el montaje y el filtro sin IA configurada."""
    if not vod_id:
        info = twitch.canal(conf["twitch"], n=5)
        terminados = [x for x in info["vods"] if twitch.terminado(x, info)]
        if not terminados:
            raise SystemExit("No hay ningún VOD terminado en Twitch")
        vod_id = terminados[0]["id"]
    if solo.startswith("explorar"):                 # «explorar» o «explorar:20» (segundos por ventana)
        paso = int(solo.split(":", 1)[1]) if ":" in solo else 60
        return explorar(conf, vod_id, trabajo, minutos=momento, paso=paso)
    ruta = os.path.join(trabajo, "estado_prueba", "estado.json")
    shutil.rmtree(os.path.dirname(ruta), ignore_errors=True)
    from . import vision                            # SOLO EN ESTA RAMA DE PRUEBA
    vod, _ = _buscar_vod(conf, vod_id)
    fotograma, caidos = _fotogramas(conf, vod, {}), set()
    cs = conf.get("seleccion") or conf
    for que, a0, b0 in (("1:19 camion", 4742, 4788), ("cisterna", 855, 902), ("1:14 furgoneta", 4470, 4502)):
        for t in range(a0, b0 + 1, 6):
            fotos = [(d, fotograma(t + d)) for d in seleccion.CERCA_DEL_GOLPE]
            fotos = [(d, f) for d, f in fotos if f is not None]
            r = vision.mirar([f for _, f in fotos], conf, print, caidos, vueltas=1, pregunta=seleccion.CHOQUE.format(
                n=len(fotos), segundos=", ".join(f"{k}={d:+.1f}" for k, (d, _) in enumerate(fotos, 1)))) if fotos else None
            x = (r or {}).get("bruto") or {}
            print(f"[miro] {que} {seleccion.hms(t)}: {len(fotos)} fotos · {x.get('hay')} nota {x.get('nota')} clave {x.get('clave')} · {str(x.get('que_pasa') or x.get('descripcion'))[:170]}")
    raise SystemExit(0)
    if solo == "manual":
        # Shorts elegidos a mano: «inicio-fin|título;inicio-fin|título…» (tiempos como 0:06:10)
        vod, _ = _buscar_vod(conf, vod_id)
        e = est.cargar(ruta)
        v0 = est.entrada(e, vod)
        v0["momentos"] = []
        for trozo in [x for x in momento.split(";") if x.strip()]:
            rango, _, resto = trozo.partition("|")
            partes = [x.strip() for x in resto.split("|")]
            titulo = partes[0]
            cuando = partes[1] if len(partes) > 1 and partes[1] else None    # 2026-12-18T18:00:00Z
            revisado = len(partes) > 2 and partes[2] == "revisado"
            if cuando and not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", cuando):
                raise SystemExit(f"fecha no válida: {cuando!r} (usa 2026-12-18T18:00:00Z, en UTC)")
            a, _, b = rango.strip().partition("-")
            ini, fin = seleccion.leer_tiempo(a.strip()), seleccion.leer_tiempo(b.strip())
            if ini is None or fin is None or not 10 <= fin - ini <= 120 or not titulo.strip():
                raise SystemExit(f"Short a mano no válido: {trozo!r} (usa 0:06:10-0:06:55|Título; 10-120 s)")
            v0["momentos"].append({"inicio": ini, "fin": fin, "titulo": titulo.strip(), "gancho": "",
                                   "por_que": "elegido a mano", "tipo": "manual", "nota": 10, "spoiler": False,
                                   "cinematica": False, "sexual": False,
                                   **({"publicar_en": cuando} if cuando else {}),
                                   **({"revisado_a_mano": True} if revisado else {})})
        v0["reserva"] = []
        est.guardar(e, ruta)
        print(f"[prueba] {len(v0['momentos'])} Shorts elegidos a mano")
        solo, momento = "", ""
    if momento:
        t = seleccion.leer_tiempo(momento)
        if t is None:
            raise SystemExit(f"momento no válido: {momento!r} (usa 1:23:00)")
        vod, _ = _buscar_vod(conf, vod_id)
        e = est.cargar(ruta)
        v0 = est.entrada(e, vod)
        v0["momentos"] = [{"inicio": t, "fin": t + 40, "titulo": "Prueba de montaje (momento elegido a mano)",
                           "gancho": "", "por_que": "prueba", "tipo": "prueba", "nota": 5,
                           "spoiler": False, "cinematica": False, "sexual": False}]
        v0["reserva"] = []
        est.guardar(e, ruta)
        print(f"[prueba] sin IA: monto 40 s desde {seleccion.hms(t)}")
    v = procesar(conf, ruta, vod_id, trabajo, modo="prueba", subir_privado=subir_privado, solo=solo,
                 subir_publico=subir_publico)
    analisis = est.cargar_analisis(ruta, vod_id)
    if analisis:
        resumen_analisis(analisis, conf, v)
    print(json.dumps({k: v.get(k) for k in ("estado", "momentos", "error", "yt_directo")}, ensure_ascii=False, indent=1))
    return v


def resumen_analisis(analisis, conf=None, vod=None, muestras=24):
    """Cifras del análisis y unas pocas líneas de muestra de lo que lee la IA (la línea de
    tiempo entera va en el artefacto, no en el registro, que en un repo público lo ve cualquiera)."""
    vs = analisis["ventanas"]
    tipos = collections.Counter(seleccion.tipo_ventana(v) for v in vs)
    print(f"\n[resumen] {analisis.get('fotogramas', '?')} fotogramas · {len(vs)} ventanas de {analisis['paso']} s · "
          + " · ".join(f"{k}: {n}" for k, n in sorted(tipos.items()))
          + f" · {len(analisis['subtitulos'])} subtítulos · {len(analisis.get('misiones') or [])} vistas de menú")
    for m in analisis.get("misiones") or []:
        print(f"[resumen] menú en {seleccion.hms(m['t'])}: capítulo {m.get('capitulo')} — {m.get('mision')}")
    if analisis.get("fallos"):
        print("[resumen] HAS FALLADO en: " + ", ".join(seleccion.hms(f) for f in analisis["fallos"]))
    lin = seleccion.Linea(analisis)
    if conf is not None:
        # Tamaño de lo que se manda a la IA por tramo (Groq gratis admite ~8000 tokens por minuto,
        # contando la respuesta máxima): ~3,5 caracteres por token en castellano.
        for t0, t1 in seleccion.tramos(analisis["duracion"], conf.get("tramo_minutos", 30)):
            n = len(seleccion.SISTEMA) + len(seleccion.contenido(vod or {}, None, lin, t0, t1, []))
            print(f"[resumen] tramo {seleccion.hms(t0)}-{seleccion.hms(t1)}: {n} caracteres (~{n // 3.5:.0f} tokens)")
    linea = lin.texto(0, analisis["duracion"] + 1).splitlines()
    paso = max(1, len(linea) // muestras)
    for x in linea[::paso][:muestras]:
        print(f"[muestra] {x[:150]}")


class AvisoDiag(Exception):
    """Algo que no se puede comprobar ahora pero no es un fallo (sale con ⚠️ y no pone el diagnóstico en rojo)."""


def _probar(nombre, f):
    try:
        res = f()
        print(f"✅ {nombre}: {res}")
        return True
    except AvisoDiag as e:
        print(f"⚠️ {nombre}: {red.sin_urls(e)[:300]}")
        return True
    except Exception as e:  # el diagnóstico enseña el fallo y sigue
        print(f"❌ {nombre}: {type(e).__name__}: {red.sin_urls(e)[:300]}")
        return False


def diagnostico(conf):
    ok = True
    info = {}

    def twitch_canal():
        info.update(twitch.canal(conf["twitch"], n=5))
        for x in info["vods"]:
            print(f"   VOD {x['id']} · {x.get('creado', '')[:10]} · {x['titulo'][:80]}")
        return f"{len(info['vods'])} VOD; en directo: {'sí' if info['en_directo'] else 'no'}"
    ok &= _probar("Twitch (lista de VOD)", twitch_canal)

    def alinear():
        acceso, videos = youtube.token_acceso(), youtube.videos_del_canal(conf["youtube_canal"])
        for x in (info.get("vods") or [])[:3]:
            tramos = youtube.alinear_directo(acceso, x["titulo"], x["creado"], videos)
            print(f"   {x['titulo'][:40]} → " + (", ".join(f"{t[0]} desfase {t[1]:+.0f} s" if t[1] is not None else t[0]
                                                         for t in tramos) or "no está en YouTube"))
        return "ok"
    ok &= _probar("YouTube (directo al segundo)", alinear)

    def principal_canal():
        cred = {"YT_CLIENT_ID": os.environ.get("YT_CLIENT_ID", ""), "YT_CLIENT_SECRET": os.environ.get("YT_CLIENT_SECRET", ""),
                "YT_REFRESH_TOKEN": os.environ.get("YT_REFRESH_TOKEN_PRINCIPAL", "")}
        if not cred["YT_REFRESH_TOKEN"]:
            raise RuntimeError("falta el secreto YT_REFRESH_TOKEN_PRINCIPAL")
        acceso = youtube.token_acceso(cred)
        print(f"   permisos de la clave: {youtube.nombres_permisos(youtube.PERMISOS)} (sin editar vídeos: Juan no lo da)")
        r = red.pedir(f"{youtube.API}/channels?part=snippet&mine=true", cabeceras={"Authorization": "Bearer " + acceso})
        nombre = ((r.json().get("items") or [{}])[0].get("snippet") or {}).get("title", "?") if r.ok else "?"
        lista = youtube.listar_subidas(acceso, n=5)
        for x in [x for x in lista if x["privacidad"] == "public"][:3]:   # el registro es público
            print(f"   {x['id']} · {x['duracion']} · {x['titulo'][:70]}")
        if lista and os.environ.get("GITHUB_OUTPUT"):
            largos = [x for x in lista if x["segundos"] > 180 and x["privacidad"] == "public"]
            if largos:
                with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                    f.write(f"video_principal={largos[0]['id']}\n")
        return f"canal «{nombre}»" + (" (caduca en " + str(int(youtube.CADUCA_EN) // 3600) + " h)" if youtube.CADUCA_EN else "")
    ok &= _probar("YouTube canal principal (Shorts de vídeos largos)", principal_canal)

    def subidas():
        lista = youtube.listar_subidas(youtube.token_acceso())
        print("   permiso de YouTube: " + (f"CADUCA en {int(youtube.CADUCA_EN) // 3600} h (creado en modo «Prueba»)"
                                           if youtube.CADUCA_EN else "sin caducidad (proyecto en producción)"))
        for x in lista:                             # el registro es público: lo privado, sin id ni título
            if x["privacidad"] == "public":
                print(f"   {x['id']} · {x['duracion']} · {x['titulo'][:70]}" + (f" · ⚠️ {x['bloqueo']}" if x['bloqueo'] else ""))
            else:
                print("   (privado o programado)"
                      + (f" · ⚠️ {x['bloqueo']}" if x['bloqueo'] else ""))
        return f"{len(lista)} subidas"
    ok &= _probar("YouTube (últimas subidas)", subidas)

    def ultimo_vod():
        if not info.get("vods"):                    # (Twitch borra los directos a los 7 días: puede no haber ninguno)
            raise AvisoDiag("sin VODs ahora mismo (Twitch no guarda ningún directo del canal): no hay nada que leer")
        return info["vods"][0]["id"]

    def lectura():
        from . import hls
        u = twitch.urls_hls(ultimo_vod())
        lista = hls.cargar(u["video"])
        p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:format=start_time", "-of", "json", u["video"]],
                           capture_output=True, text=True, timeout=120, env=red.entorno_minimo())
        try:
            j = json.loads(p.stdout or "{}")
            st = j["streams"][0]
        except (ValueError, KeyError, IndexError):
            raise RuntimeError(f"ffprobe no lee el vídeo: {p.stderr.strip()[-200:]}")
        inicio = (j.get("format") or {}).get("start_time", "?")
        return (f"vídeo {st.get('width')}x{st.get('height')}; audio {'aparte' if u['audio'] != u['video'] else 'junto'}; "
                f"{len(lista.segmentos)} segmentos ({lista.duracion / 60:.0f} min); la emisión empieza en {inicio} s")
    ok &= _probar("Twitch (lectura del VOD)", lectura)

    def chat():                                     # solo números: el registro es público
        mensajes = twitch.chat_vod(ultimo_vod(), timeout_total=40)
        if not mensajes:
            return "Twitch responde, pero sin mensajes en ese VOD"
        return (f"{len(mensajes)} mensajes leídos (del segundo {mensajes[0][0]} al {mensajes[-1][0]}) del último VOD")
    _probar("Twitch (chat del VOD)", chat)          # informativo: sin chat todo sigue igual

    def herramientas():
        ff = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True,
                            env=red.entorno_minimo()).stdout.split("\n")[0][:40]
        langs = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True,
                               env=red.entorno_minimo()).stdout
        if "spa" not in langs.split():
            raise RuntimeError("tesseract sin castellano (spa)")
        try:
            import nudenet  # noqa: F401
            nude = "NudeNet ok"
        except Exception as e:
            raise RuntimeError(f"NudeNet no carga ({type(e).__name__})")
        return f"{ff}; tesseract con spa; {nude}"
    ok &= _probar("Herramientas", herramientas)

    def tiempos():
        from . import autoprueba
        return autoprueba.tiempos()
    ok &= _probar("Tiempos (ffmpeg)", tiempos)

    alguna_ia = False
    for p in conf["ia"]["proveedores"]:
        nombre = p["nombre"]
        if p not in ia.proveedores(conf):
            print(f"➖ IA {nombre}: sin configurar")
            continue

        def llamar(p=p):
            out = ia._llamar(p, "Responde solo con JSON.", 'Devuelve exactamente {"ok": true}')
            if out.get("ok") is not True:
                raise RuntimeError(f"respuesta rara: {str(out)[:80]}")
            return "responde"
        res = _probar(f"IA {nombre}" + (f" ({p['modelo']}, clave propia de Google)" if p.get("permitir_google") else ""),
                      llamar)
        alguna_ia |= res
        if p.get("pasarela") and not res:
            print("   (si la LXC de super-ia está apagada es normal: se usan las siguientes)")
    def vista():
        import cv2
        import numpy as np
        from . import vision
        img = np.full((360, 640, 3), (40, 120, 30), np.uint8)       # césped verde
        cv2.circle(img, (320, 180), 90, (0, 0, 230), -1)              # pelota roja
        cv2.putText(img, "GOL", (250, 330), cv2.FONT_HERSHEY_DUPLEX, 2, (255, 255, 255), 4)
        v = vision.mirar([img, img[:, ::-1], img, img[:, ::-1]], conf, print)    # como en un clip: 4 fotogramas
        if not v:
            raise RuntimeError("ningún modelo con visión respondió (los títulos se harán sin mirar la imagen)")
        return f"{v['modelo']} ve: «{v['descripcion'][:120]}»"
    _probar("IA con visión (mirar los clips)", vista)
    if not ia.proveedores(conf):
        print("❌ IA: no hay ninguna configurada (faltan SUPER_IA_URL y SUPER_IA_KEY, o GROQ_API_KEY)")
        ok = False
    elif not alguna_ia:
        print("❌ IA: ninguna responde; sin IA no se pueden elegir momentos")
        ok = False

    if youtube.credenciales():
        def yt():
            acceso = youtube.token_acceso()
            cid, nombre = youtube.canal_del_token(acceso)
            if cid != conf["youtube_canal"]:
                raise RuntimeError(f"el token es de «{nombre}» ({cid}), no de {conf['youtube_canal']}")
            return f"token del canal «{nombre}»"
        ok &= _probar("YouTube (token)", yt)
    elif os.environ.get("YT_CLIENT_ID", "").strip() and os.environ.get("YT_CLIENT_SECRET", "").strip():
        ok &= _probar("YouTube (cliente de Google)", youtube.comprobar_cliente)
        print("➖ YouTube: falta YT_REFRESH_TOKEN (sale de «Autorizar YouTube.bat»)")
    else:
        print("❌ YouTube: faltan los secretos YT_CLIENT_ID, YT_CLIENT_SECRET y YT_REFRESH_TOKEN "
              "(hacen falta para subir lo que pidas con /subir)")
        ok = False
    ok &= _probar("YouTube (RSS del canal)", lambda: f"{len(youtube.videos_del_canal(conf['youtube_canal']))} vídeos")
    if largos.credenciales():
        def yt_principal():                         # (el id de un canal es público: se puede enseñar)
            cid, nombre = youtube.canal_del_token(largos.acceso())
            if cid == conf["youtube_canal"] or "cacharrear" not in nombre.lower():
                raise RuntimeError(f"la clave del canal principal es de «{nombre}» ({cid})")
            fijo = conf.get("youtube_canal_principal")
            if fijo and fijo != cid:
                raise RuntimeError(f"config.json dice {fijo}, pero la clave es de {cid}")
            return f"«{nombre}» ({cid})" + ("" if fijo else "; ponlo en config.json → youtube_canal_principal")
        ok &= _probar("YouTube (canal principal)", yt_principal)
    print("Publicar: solo lo que Juan pide con /subir (el modo que subía solo se quitó el 20-dic)")
    if os.environ.get("TELEGRAM_CHAT_ID"):
        def bot():
            if not ordenes.token_ordenes():
                raise RuntimeError("falta TELEGRAM_ORDENES_TOKEN: hace falta un bot propio para leer las órdenes "
                                   "(el de TELEGRAM_TOKEN es el de moderación y no se puede compartir)")
            r = ordenes._api("getMe")
            yo = (r.json().get("result") or {}) if r.ok else {}
            if not yo:
                raise RuntimeError(f"el token de órdenes no vale (HTTP {r.status})")
            w = ordenes._api("getWebhookInfo")
            gancho = ((w.json().get("result") or {}).get("url") if w.ok else "") or ""
            if gancho:
                raise RuntimeError(f"el bot @{yo.get('username')} tiene un webhook puesto: así no puede leer órdenes")
            c = ordenes._api("getChat", {"chat_id": os.environ.get("TELEGRAM_CHAT_ID", "")})
            if not c.ok:
                try:
                    por_que = c.json().get("description") or ""
                except ValueError:
                    por_que = ""
                raise RuntimeError(f"@{yo.get('username')} no ve el canal de avisos (HTTP {c.status}: {por_que[:120]}); "
                                   "comprueba que sigue de administrador")
            tipo = ((c.json().get("result") or {}).get("type") or "?") if c.ok else "?"   # (no el nombre del grupo privado)
            return f"bot @{yo.get('username')} listo para leer órdenes en el chat de avisos ({tipo}) (/subir, /no…)"
        _probar("Telegram (órdenes)", bot)
    return ok
