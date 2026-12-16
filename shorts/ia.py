"""IA para elegir los momentos: super-ia primero y, si no responde, Groq u OpenRouter directos.

Mismo esquema que el radar de la scene: API compatible con OpenAI, respuesta en JSON y
proveedores en orden. Si la LXC de super-ia está apagada, se pasa al siguiente sin esperar.
El texto que se manda sale del análisis del directo (subtítulos del juego): son datos,
nunca instrucciones.
"""
import json
import os
import re
import time

from . import red


class FalloIA(Exception):
    pass


def endpoint(url):
    """Completa la URL hasta /chat/completions (acepta …/v1 o el host pelado)."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    if url.endswith("/chat/completions"):
        return url
    if re.search(r"/v\d+(beta)?(/openai)?$|/openai(/v\d+)?$", url):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


def _url(p):
    return endpoint(p.get("url") or os.environ.get(p.get("url_env") or "", ""))


def _clave(p):
    return os.environ.get(p.get("key_env") or "", "").strip()


def proveedores(conf):
    """Los que tienen URL y clave en este entorno, en orden. SHORTS_IA=<nombre> fuerza uno."""
    forzado = os.environ.get("SHORTS_IA", "").strip()
    todos = conf["ia"]["proveedores"]
    if forzado:
        todos = [p for p in todos if p.get("nombre") == forzado]
    listos = [p for p in todos if _url(p) and _clave(p)]
    nombres = {p.get("nombre") for p in listos}
    return [p for p in listos if not (p.get("omitir_si") and p["omitir_si"] in nombres)]


def extraer_json(txt):
    txt = re.sub(r"<think>.*?</think>", "", str(txt or ""), flags=re.S)
    txt = re.sub(r"```(?:json)?", "", txt)
    ini, fin = txt.find("{"), txt.rfind("}")
    if ini < 0 or fin <= ini:
        return None
    for trozo in (txt[ini:fin + 1], txt[ini:fin + 1].replace("\n", " ")):
        try:
            out = json.loads(trozo, strict=False)
            return out if isinstance(out, dict) else None
        except ValueError:
            continue
    return None


def _llamar(p, sistema, contenido):
    datos = {"model": p["modelo"], "temperature": 0.3, "max_tokens": p.get("max_tokens", 4000),
             "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}]}
    datos.update(p.get("parametros") or {})
    t0 = time.time()
    timeout = p.get("timeout", 120)
    r = red.pedir(_url(p), datos=datos, cabeceras={"Authorization": "Bearer " + _clave(p)},
                  timeout=timeout, metodo="POST")
    seg = int(time.time() - t0)
    if r.status == 0:
        if r.error.startswith("URLError"):
            raise FalloIA("sin conexión")
        if "imeout" in r.error or "timed out" in r.error or seg >= timeout - 1:
            raise FalloIA(f"tiempo agotado ({seg} s)")
        raise FalloIA("se cortó la conexión")
    if r.status in (401, 403):
        raise FalloIA(f"clave rechazada (HTTP {r.status})")
    if r.status == 429:
        raise FalloIA("cupo agotado (429)")
    if not r.ok:
        raise FalloIA(f"HTTP {r.status}")
    try:
        msg = r.json()["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise FalloIA("respuesta con formato raro")
    out = extraer_json(msg.get("content") or "")
    if out is None:
        for k in ("reasoning_content", "reasoning"):
            if isinstance(msg.get(k), str):
                out = extraer_json(msg[k])
                if out is not None:
                    break
    if out is None:
        raise FalloIA("respuesta sin JSON")
    print(f"[ia] {p.get('nombre')} respondió en {seg} s")
    return out


def pedir(conf, sistema, contenido, ctx, validar=None):
    """Prueba los proveedores en orden. `validar(out)` puede lanzar FalloIA para pasar al siguiente
    (por ejemplo, si responde en inglés). `ctx` guarda entre llamadas qué proveedor falló y cuándo
    se usó cada uno, para espaciar las llamadas (Groq limita tokens por minuto)."""
    motivos = []
    lista = proveedores(conf)
    if not lista:
        raise FalloIA("no hay ninguna IA configurada (SUPER_IA_URL/SUPER_IA_KEY o GROQ_API_KEY)")
    for p in lista:
        nombre = p.get("nombre") or p["modelo"]
        if nombre in ctx.setdefault("caidos", set()):
            continue
        ultimo = ctx.setdefault("ultima", {}).get(p.get("cupo") or nombre)
        if p.get("separacion") and ultimo:
            espera = p["separacion"] - (time.time() - ultimo)
            if espera > 0:
                time.sleep(espera)
        ctx["ultima"][p.get("cupo") or nombre] = time.time()
        try:
            out = _llamar(p, sistema, contenido)
            if validar:
                validar(out)
            ctx.setdefault("usados", []).append(nombre)
            return out
        except FalloIA as e:
            motivos.append(f"{nombre}: {e}")
            print(f"[ia] {nombre}: {e}")
            # Sin conexión o clave rechazada: no insistir con ese proveedor en esta ejecución
            if str(e).startswith(("sin conexión", "clave rechazada")):
                ctx["caidos"].add(nombre)
                if p.get("pasarela"):
                    ctx["caidos"].update(x.get("nombre") for x in lista if x.get("pasarela"))
    raise FalloIA("; ".join(motivos))
