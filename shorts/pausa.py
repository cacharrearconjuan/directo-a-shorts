"""La pausa cuando YouTube frena la conexión de casa («demuestra que no eres un robot»).

No es un fallo de ninguna idea ni se arregla insistiendo: se deja de pedirle vídeos a YouTube una hora y, si sigue
igual, tres más cada vez. La pausa es común: un bloqueo deja en espera toda la cola que necesita YouTube, sin sumar
fallos, y se avisa una sola vez. Cada idea espera hasta media hora antes de su hora (se adelanta el intento para que
le dé tiempo) y las de «ya», un día como mucho; después se devuelven. Nunca se publica nada fuera de su hora.

En estado.json (público), dentro de «latido», solo fechas y cuentas, nada de qué vídeos eran:
  pausa_youtube_hasta    no se le pide nada a YouTube hasta entonces
  pausa_youtube_desde    primer bloqueo de la racha
  pausa_youtube_ultimo   último bloqueo
  pausa_youtube_veces    bloqueos seguidos
  pausa_youtube_avisada  ya se ha avisado de esta racha
  pausa_youtube_modificada  cuándo pasó lo último que se sabe (un bloqueo o una descarga buena). Con dos trabajos
                         guardando a la vez, mezclar.py se queda con el bloque entero más reciente
  youtube_bajada         última descarga buena
Las descargas las apunta fuente.CONEXION; `al_acabar` lo pasa al estado."""
from datetime import datetime, timedelta

from . import estado as est
from . import fuente, largos, ordenes, youtube

PRIMERA, SIGUIENTES = timedelta(hours=1), timedelta(hours=3)
MARGEN = timedelta(minutes=30)                      # lo último que se apura antes de la hora de una idea
ENTRE_INTENTOS = timedelta(minutes=30)              # aunque una idea tenga prisa, nunca más seguido que esto
OTRA_RACHA = timedelta(hours=6)                     # sin noticias desde que acabó la pausa: el bloqueo es otro
TOPE_YA = timedelta(hours=24)
CLAVES = ("pausa_youtube_hasta", "pausa_youtube_desde", "pausa_youtube_ultimo", "pausa_youtube_veces",
          "pausa_youtube_avisada")


def activa(e, ahora=None):
    """Hasta cuándo no se le pide nada a YouTube; None si no hay pausa. Una fecha vacía, estropeada o más lejana de lo
    que puede durar una pausa no cuenta: ante la duda, la cola sigue."""
    ahora = ahora or est.ahora()
    lat = e.get("latido")
    hasta = est.fecha(lat.get("pausa_youtube_hasta")) if isinstance(lat, dict) else None
    return hasta if hasta and ahora < hasta <= ahora + SIGUIENTES + timedelta(hours=1) else None


def _veces(lat):
    try:
        return max(0, int(lat.get("pausa_youtube_veces") or 0))
    except (TypeError, ValueError):
        return 0


def _min(delta):
    return int(delta.total_seconds() // 60)


def anotar(e, ahora=None, registro=print):
    """YouTube acaba de frenar la conexión: empieza la pausa o se alarga (con una en marcha, se queda como está)."""
    ahora = ahora or est.ahora()
    if activa(e, ahora):
        return
    lat = e.setdefault("latido", {})
    antes = est.fecha(lat.get("pausa_youtube_hasta"))
    if not antes or ahora - antes > OTRA_RACHA:
        for k in CLAVES:
            lat.pop(k, None)
        lat["pausa_youtube_desde"] = est.iso(ahora)
    veces = _veces(lat) + 1
    hasta = ahora + (PRIMERA if veces == 1 else SIGUIENTES)
    lat.update(pausa_youtube_veces=veces, pausa_youtube_ultimo=est.iso(ahora), pausa_youtube_hasta=est.iso(hasta),
               pausa_youtube_modificada=est.iso(ahora))
    bajada = est.fecha(lat.get("youtube_bajada"))
    registro(f"[pausa] YouTube limita la conexión de casa: bloqueo {veces} seguido, "
             f"{_min(ahora - (est.fecha(lat.get('pausa_youtube_desde')) or ahora))} min desde el primero; "
             + (f"última descarga buena hace {_min(ahora - bajada)} min" if bajada else "sin descargas buenas apuntadas"))


def levantar(e, ahora=None, registro=print):
    """YouTube ha dejado bajar con el cliente normal: se acabó la pausa y lo que esperaba puede seguir."""
    ahora = ahora or est.ahora()
    lat = e.setdefault("latido", {})
    lat["youtube_bajada"] = est.iso(ahora)
    if lat.get("pausa_youtube_desde"):
        registro(f"[pausa] YouTube vuelve a dejar: {_min(ahora - (est.fecha(lat['pausa_youtube_desde']) or ahora))} min desde "
                 f"el primer bloqueo, {lat.get('pausa_youtube_veces')} seguido(s)")
    for k in CLAVES:
        lat.pop(k, None)
    lat["pausa_youtube_modificada"] = est.iso(ahora)
    for _, _, i in _ideas(e):
        if i.get("limitada_desde"):                 # («esperaba» se queda: si se le pasó la hora, se devuelve)
            for k in ("limitada_desde", "reintentar_en", "error"):
                i.pop(k, None)


def _ideas(e):
    for k, v in (e.get("vods") or {}).items():
        for i in v.get("ideas") or []:
            yield k, v, i


def _de_youtube(clave):
    return largos.es_largo(clave) or bool(youtube.id_directo(clave))


def _esperan(e, hasta):
    """Las ideas en cola a las que frena la pausa: las que necesitan YouTube y no esperan ya a algo posterior (a que se
    publique el vídeo o a que vuelva la cuota)."""
    for k, _, i in _ideas(e):
        if i.get("estado") != "en_cola":
            continue
        r = est.fecha(i.get("reintentar_en"))
        if i.get("limitada_desde") or (_de_youtube(k) and (r is None or r < hasta)):
            yield k, i


def repartir(e, ahora=None, registro=print):
    """Con la pausa en marcha: deja en espera lo que haya en la cola (también lo pedido después), adelanta el próximo
    intento si alguna idea tiene prisa, devuelve las que ya no llegan y avisa, una vez por racha."""
    ahora = ahora or est.ahora()
    hasta = activa(e, ahora)
    if not hasta:
        return
    lat = e["latido"]
    ultimo = est.fecha(lat.get("pausa_youtube_ultimo")) or ahora
    frenadas, no_llegan = [], []
    for k, i in _esperan(e, hasta):
        desde = est.fecha(i.get("limitada_desde")) or ahora
        i["limitada_desde"] = est.iso(desde)
        sale = est.fecha(i.get("publicar_en"))
        if i.get("subiendo_desde"):                 # (quizá YouTube ya la tiene: eso se mira al montarla, no se devuelve)
            pass
        elif (sale and sale - MARGEN < ultimo + ENTRE_INTENTOS) or (not sale and ahora - desde >= TOPE_YA):
            no_llegan.append((k, i))
            continue
        elif sale:
            hasta = min(hasta, sale - MARGEN)
        frenadas.append(i)
    lat["pausa_youtube_hasta"] = est.iso(hasta)
    for i in frenadas:
        i.update(reintentar_en=est.iso(hasta), esperaba=True, error="YouTube limita la conexión")
    tiktok = [i for _, i in ordenes.tiktok_pendientes(e, ahora)]
    for i in tiktok:
        i["tiktok_reintentar"] = est.iso(hasta)
    for k, i in no_llegan:
        largos._devolver(i, f"YouTube tiene frenada la conexión de casa y no me da tiempo a montarla. Pídela otra vez con "
                            f"/subir {i['n']} y otra hora.", marca=" 🔧" if largos.es_largo(k) else "")
    if (frenadas or tiktok) and not lat.get("pausa_youtube_avisada"):
        cuales = ", ".join(str(n) for n in sorted({i["n"] for i in frenadas + tiktok}))
        if ordenes.mandar("⏸ YouTube ha frenado la conexión de casa (pide demostrar que no es un robot) y no me deja bajar "
                          f"vídeos. En espera: {cuales}. Lo pruebo otra vez el {ordenes.bonito(est.iso(hasta))} y, si sigue "
                          "igual, cada 3 horas. No cuenta como fallo ni hace falta que hagas nada: las que tienen hora saldrán "
                          "a su hora, y si a alguna no le da tiempo te pediré otra."):
            lat["pausa_youtube_avisada"] = True
    if frenadas or tiktok or no_llegan:
        registro(f"[pausa] {len(frenadas)} idea(s) y {len(tiktok)} de TikTok en espera, {len(no_llegan)} devuelta(s); "
                 f"próximo intento en {max(0, _min(hasta - ahora))} min")


def _cuando(x):
    """La hora de lo que pasó: un trabajo largo guarda mucho después, y mandaría sobre algo más nuevo de otro."""
    return x if isinstance(x, datetime) else None


def al_acabar(ruta_estado, registro=print):
    """Después de usar YouTube: pasa al estado lo que ha ido apuntando fuente.CONEXION. Dice si sigue la pausa."""
    c = fuente.CONEXION
    bajado, bloqueado = c["bajado"], c["bloqueado"]
    c.update(bajado=False, bloqueado=False)
    e = est.cargar(ruta_estado)
    if bajado:
        levantar(e, _cuando(bajado), registro)
    if bloqueado:
        anotar(e, _cuando(bloqueado), registro)
    habia = activa(e)
    repartir(e, registro=registro)
    if bajado or bloqueado or habia:
        est.guardar(e, ruta_estado)
    return activa(e) is not None
