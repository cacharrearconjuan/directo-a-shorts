"""Modo discreto: lo que se puede guardar y escribir de un vídeo en Oculto (el repositorio, sus registros y la
rama «estado» son públicos).

- Cifrado autenticado con la biblioteca estándar y claves derivadas de YT_CLIENT_SECRET.
- `sellar` / `abrir`: lo llaman est.guardar y est.cargar. En el disco, de una entrada «yt_h:…» y de sus ideas solo
  quedan a la vista los campos de las listas V_PUBLICOS e IDEA_PUBLICOS; todo lo demás (también lo que se añada en el
  futuro) va cifrado en «priv». En memoria, el resto del programa lo ve entero.
- `registro_discreto`: en el registro solo sale lo que se marca a mano con `Publico` (estados y cifras).
"""
import base64
import hashlib
import hmac
import json
import os
import re

PREFIJO_OCULTO = "yt_h:"
PREFIJO_ENVIO = "enc:"                              # «vod» cifrado que viaja al trabajo «largo»

V_PUBLICOS = {"estado", "intentos", "canal", "oculto", "oculto_enc", "actualizado", "siguiente", "pedido_en", "base",
              "reintentos", "fallos_lanzar", "trabajo_id", "aviso_pendiente", "motivo", "error"}
IDEA_PUBLICOS = {"n", "estado", "publicar_en", "reintentar_en", "subiendo_desde", "fallos", "error", "frenada_por",
                 "espera_publicacion", "revisado_a_mano", "tiktok", "tiktok_en", "tiktok_fallos", "tiktok_reintentar"}
EFIMEROS = ("pedido_video", "pedido_directo", "_pedidos_idiomas")   # órdenes con enlaces: nunca al disco
ILEGIBLE = "_ilegible"                              # (solo en memoria) sin la clave, o con otra: no se pudo abrir


def clave(proposito):
    secreto = os.environ.get("YT_CLIENT_SECRET", "").encode("utf-8")
    if not secreto:
        raise RuntimeError("falta YT_CLIENT_SECRET para el modo discreto")
    return hmac.new(secreto, f"directo-a-shorts:{proposito}:v1".encode("utf-8"), hashlib.sha256).digest()


def huella_largo(yt_id):
    """Clave no reversible para vídeos ocultos en estado.json (HMAC-SHA256 derivado de YT_CLIENT_SECRET)."""
    return PREFIJO_OCULTO + hmac.new(clave("id"), str(yt_id).encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def huella_aviso(texto):
    """Marca de «esto ya lo avisé» sin decir de qué vídeos era (llevaba ids y títulos de lo programado)."""
    try:
        k = clave("aviso")
    except RuntimeError:                            # (sin clave, al menos no va en claro)
        k = b"directo-a-shorts"
    return "a:" + hmac.new(k, str(texto).encode("utf-8"), hashlib.sha256).hexdigest()[:24]


# --- Cifrado ---------------------------------------------------------------------------------

def _flujo_sha256(enc_key, nonce, largo):
    out = bytearray()
    bloque = 0
    while len(out) < largo:
        out.extend(hashlib.sha256(enc_key + nonce + bloque.to_bytes(8, "big")).digest())
        bloque += 1
    return bytes(out[:largo])


def cifrar_discreto(datos):
    """Cifrado autenticado (Encrypt-then-MAC: SHA-256 CTR + HMAC-SHA256) usando solo biblioteca estándar."""
    plano = json.dumps(datos, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(16)
    enc_key = clave("enc")
    mac_key = clave("mac")
    flujo = _flujo_sha256(enc_key, nonce, len(plano))
    ct = bytes(a ^ b for a, b in zip(plano, flujo))
    tag = hmac.new(mac_key, b"v1" + nonce + ct, hashlib.sha256).digest()
    return "v1:" + base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")


def descifrar_discreto(token):
    """Verifica el HMAC antes de descifrar y devuelve el diccionario original; ValueError si está alterado."""
    t = str(token or "")
    if not t.startswith("v1:"):
        raise ValueError("formato cifrado no válido")
    raw = base64.urlsafe_b64decode(t[3:].encode("ascii"))
    if len(raw) < 48:
        raise ValueError("dato cifrado truncado")
    nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
    mac_key = clave("mac")
    esperado = hmac.new(mac_key, b"v1" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, esperado):
        raise ValueError("integridad inválida en dato cifrado")
    enc_key = clave("enc")
    flujo = _flujo_sha256(enc_key, nonce, len(ct))
    plano = bytes(a ^ b for a, b in zip(ct, flujo))
    datos = json.loads(plano.decode("utf-8"))
    if not isinstance(datos, dict):
        raise ValueError("contenido descifrado no es un objeto")
    return datos


def recifrar(datos, anterior):
    """`datos` cifrados. Si `anterior` ya dice lo mismo, se queda tal cual: con un nonce nuevo en cada guardado, el
    estado cambiaría en cada ronda (un commit cada 10 min) y al mezclar parecería que lo tocaron los dos."""
    if anterior:
        try:
            if descifrar_discreto(anterior) == datos:
                return anterior
        except (ValueError, RuntimeError):
            pass
    return cifrar_discreto(datos)


# --- Estado ----------------------------------------------------------------------------------

def _sellar_campos(d, publicos, fuera=()):
    out = {k: x for k, x in d.items() if k in publicos}
    if d.get(ILEGIBLE):                             # no se pudo abrir: vuelve al disco como estaba
        if d.get("priv"):
            out["priv"] = d["priv"]
        return out
    # (por JSON, como se leerá luego: si no, una tupla nunca sería igual a su lista)
    resto = json.loads(json.dumps({k: x for k, x in d.items()
                                   if k not in publicos and k not in fuera and k != "priv" and not k.startswith("_")}))
    if resto:
        out["priv"] = recifrar(resto, d.get("priv"))
    return out


def sellar(e):
    """Copia de `e` lista para el disco: sin órdenes a medias y con lo de los vídeos ocultos cifrado. `e` no cambia.
    Sin YT_CLIENT_SECRET no se puede cifrar: si hubiera algo nuevo que cifrar, falla (nunca se guarda en claro)."""
    out = {k: x for k, x in e.items() if k not in EFIMEROS}
    if isinstance(e.get("vods"), dict):
        out["vods"] = {}
        for k, v in e["vods"].items():
            if str(k).startswith(PREFIJO_OCULTO) and isinstance(v, dict):
                s = _sellar_campos(v, V_PUBLICOS, fuera=("ideas",))
                if "ideas" in v:
                    s["ideas"] = [_sellar_campos(i, IDEA_PUBLICOS) for i in v["ideas"] or []]
                v = s
            out["vods"][k] = v
    return out


def _abrir_campos(d):
    if not d.get("priv"):
        return
    try:
        d.update(descifrar_discreto(d["priv"]))
    except (ValueError, RuntimeError):
        d[ILEGIBLE] = True


def abrir(e):
    """Tras leer del disco: descifra en memoria (sin la clave se queda cerrado, y así vuelve al disco)."""
    for k, v in (e.get("vods") or {}).items():
        if not (str(k).startswith(PREFIJO_OCULTO) and isinstance(v, dict)):
            continue
        _abrir_campos(v)
        for i in v.get("ideas") or []:
            _abrir_campos(i)
            if i.get(ILEGIBLE):                     # lo justo para que las listas no fallen
                for c, x in (("titulo", "(vídeo oculto)"), ("inicio", 0), ("fin", 0), ("trozos", [])):
                    i.setdefault(c, x)
    return e


# --- Errores y registro ----------------------------------------------------------------------

def categoria(ex):
    """Un fallo, en una de estas frases fijas: el texto de yt-dlp y de las excepciones puede llevar el id o el
    título."""
    t = str(ex or "")
    for patron, frase in (
            (r"private video|vídeo privado|sign in if you", "vídeo privado"),
            (r"quotaExceeded|dailyLimitExceeded|uploadLimitExceeded", "cuota de YouTube agotada"),
            (r"not a bot|\b429\b|too many|page needs to be reloaded", "YouTube limita la conexión"),
            (r"proxy", "proxy sin respuesta"),
            (r"tiempo agotado|timed? ?out|timeout", "tiempo agotado"),
            (r"integridad|cifrad|YT_CLIENT_SECRET", "no se pudo descifrar"),
            (r"video unavailable|no existe", "vídeo no disponible"),
            (r"conexi[oó]n|connection|urlerror", "error de red")):
        if re.search(patron, t, re.I):
            return frase
    return "error interno"


class Publico(str):
    """Un mensaje sin nada del vídeo (estados y cifras): puede salir en el registro de un vídeo oculto."""


def registro_discreto(registro):
    """Un `registro` que solo deja pasar los mensajes `Publico`. De los demás, una vez por etiqueta, que se omiten:
    pueden citar lo que se dice, los títulos o los motivos del juez."""
    omitidas = set()

    def reg(m):
        if isinstance(m, Publico):
            registro(str(m))
            return
        tag = re.match(r"\[[a-z]{2,12}\]", str(m))
        tag = tag.group(0) if tag else "[largos]"
        if tag not in omitidas:
            omitidas.add(tag)
            registro(f"{tag} (vídeo en Oculto: sin detalles en el registro)")
    return reg
