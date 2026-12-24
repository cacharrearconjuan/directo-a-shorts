"""python -m shorts <orden>

  mirar        ¿hay un directo terminado sin procesar? (deja «vod=…» para GitHub Actions)
  marcar       cuenta un intento antes de procesar (por si el trabajo muere a medias)
  procesar     analiza el directo, elige y manda las ideas a Telegram (nada se sube sin /subir)
  prueba       lo mismo sin tocar el estado ni publicar (o en privado con --privado)
  diagnostico  comprueba Twitch, herramientas, IA y YouTube
  ordenes      lee las órdenes de Telegram (/subir, /no, /titulo…) y contesta
  ordenes-montar  monta y sube las ideas pedidas con /subir
  preparar     deja un directo listo para sacar ideas nuevas (trabajo de /directo), sin perder las que tenía
  directo-clave  (/directo) comprueba que viene el directo y deja la clave de su caché
  directo-soltar  (/directo) si el trabajo falla, que se pueda pedir otra vez
  pedido       (proxy) deja en --archivo el vídeo pedido

El vídeo que se pide al lanzar el workflow se lee del evento (GITHUB_EVENT_PATH), no de `env:`: Actions enseña el `env:`
de cada paso y el nombre de las colas en sitios públicos. En local, `--vod`.
"""
import argparse
import os
import re
import sys

from . import pausa, principal


def _vod_evento(modo=""):
    """El «vod» del evento de Actions; con `modo`, solo si es ese el que se pidió."""
    import json
    ruta = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not ruta:
        return ""
    try:
        with open(ruta, encoding="utf-8") as f:
            ent = (json.load(f) or {}).get("inputs") or {}
        return "" if modo and ent.get("modo") != modo else str(ent.get("vod") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def _pedido(a, modo, tapar=False):
    """Lo que se pide: `--vod` o, en Actions, lo que traiga el evento de ese modo. `tapar`: si es un vídeo de YouTube, que
    el registro no enseñe su id (puede no ser público)."""
    from . import largos
    if a.vod.strip():
        return a.vod.strip()
    vod = largos.leer_envio(_vod_evento(modo))
    yt = re.search(r"(?:^ytd-|^|[=/])([A-Za-z0-9_-]{11})(?:$|[?&#])", vod) if tapar else None
    if yt and not vod.isdigit():
        largos.enmascarar(yt.group(1))
    return vod


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shorts")
    ap.add_argument("orden", choices=["mirar", "marcar", "procesar", "prueba", "diagnostico", "ordenes",
                                      "ordenes-montar", "preparar", "largo", "largo-preparar", "lote", "calendario", "directo-clave", "directo-soltar", "pedido"])
    ap.add_argument("--vod", default="", help="id del VOD de Twitch, «ytd-<id>» (directo que solo está en YouTube) o, en «largo», el id del vídeo de YouTube")
    ap.add_argument("--base", default="", help="largo: decena reservada para numerar sus ideas (170 → 171…)")
    ap.add_argument("--estado", default="_estado/estado.json")
    ap.add_argument("--trabajo", default="trabajo")
    ap.add_argument("--privado", action="store_true", help="prueba: subir en privado a YouTube")
    ap.add_argument("--momento", default="", help="prueba: montar 40 s desde aquí (1:23:00) sin IA")
    ap.add_argument("--publico", action="store_true", help="prueba: subir en PÚBLICO a YouTube (a mano)")
    ap.add_argument("--solo", default="", help="prueba: solo ese tipo de Short (racha)")
    ap.add_argument("--archivo", default="", help="pedido: dónde dejar el vídeo pedido")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    conf = principal.cargar_conf(a.config)
    if a.orden == "mirar":
        principal.mirar(conf, a.estado, forzar=_pedido(a, "ideas"))
    elif a.orden == "ordenes":
        principal.leer_ordenes(conf, a.estado)
    elif a.orden == "ordenes-montar":
        principal.montar_ordenes(conf, a.estado, a.trabajo)
    elif a.orden == "largo-preparar":
        from . import largos
        crudo = largos.leer_envio(a.vod or _vod_evento())   # (un oculto llega cifrado: «enc:…»)
        vid = principal._id_de(crudo) or crudo.removeprefix("yt:").partition("@")[0]
        largos.preparar_largo(conf, vid, ruta_estado=a.estado)
    elif a.orden == "largo":
        from . import largos
        crudo = largos.leer_envio(a.vod or _vod_evento())   # (un oculto llega cifrado: «enc:…»)
        vid, _, base = crudo.removeprefix("yt:").partition("@")   # (antes iba como «id@170»)
        vid = principal._id_de(vid) or vid
        base = a.base.strip() or base
        try:
            largos.procesar(conf, a.estado, vid, a.trabajo, base=int(base) if base.isdigit() else 0)
        finally:                                    # (si YouTube ha frenado la conexión, la cola de /subir también espera)
            pausa.al_acabar(a.estado)
    elif a.orden == "calendario":
        dias = _pedido(a, "calendario")
        principal.calendario(conf, a.estado, int(dias) if dias.isdigit() else 14)
    elif a.orden == "lote":
        principal.lote_largos(conf, a.estado, _pedido(a, "lote"))
    elif a.orden == "preparar":
        principal.preparar_directo(a.estado, _pedido(a, "directo", tapar=True))
    elif a.orden == "directo-clave":
        vod = _pedido(a, "directo", tapar=True)
        if not vod:
            sys.exit("::error::Falta el directo (vod)")
        principal.salida_github("cache_key", principal.clave_cache_directo(a.estado, vod))
    elif a.orden == "directo-soltar":
        principal.soltar_directo(a.estado, _pedido(a, "directo", tapar=True))
    elif a.orden == "pedido":
        with open(a.archivo, "w", encoding="utf-8") as f:
            f.write(_pedido(a, "proxy", tapar=True))
    elif a.orden == "marcar":
        principal.marcar(conf, a.estado, a.vod)
    elif a.orden == "procesar":
        vod = _pedido(a, "directo", tapar=True)
        if not vod:
            sys.exit("falta --vod")
        try:
            principal.procesar(conf, a.estado, vod, a.trabajo)
        finally:
            pausa.al_acabar(a.estado)
    elif a.orden == "prueba":
        principal.prueba(conf, _pedido(a, "prueba", tapar=True), a.trabajo, subir_privado=a.privado, momento=a.momento.strip(),
                         solo=a.solo.strip(), subir_publico=a.publico)
    elif a.orden == "diagnostico":
        if not principal.diagnostico(conf):
            sys.exit(1)


if __name__ == "__main__":
    main()
