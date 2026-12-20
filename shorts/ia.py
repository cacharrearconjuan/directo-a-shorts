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
    if os.environ.get("SHORTS_SIN_CASA", "").strip().lower() in ("1", "si", "true"):
        todos = [p for p in todos if not p.get("pasarela")]      # como si la LXC estuviera apagada
    listos = [p for p in todos if _url(p) and _clave(p)]
    nombres = {p.get("nombre") for p in listos}
    return [p for p in listos if not (p.get("omitir_si") and p["omitir_si"] in nombres)]


def extraer_json(txt):
    """El objeto JSON de la respuesta. Primero, del primer «{» al último «}»; si eso no vale (una llave suelta
    en el texto de antes o de después, lo vio Gemini), el primer objeto que se pueda leer entero."""
    txt = re.sub(r"<think>.*?</think>", "", str(txt or ""), flags=re.S)
    bloques = re.findall(r"```(?:json)?\s*(.*?)```", txt, flags=re.S)
    txt = re.sub(r"```(?:json)?", "", txt)
    for t in bloques + [txt]:
        ini, fin = t.find("{"), t.rfind("}")
        if ini < 0 or fin <= ini:
            continue
        for trozo in (t[ini:fin + 1], t[ini:fin + 1].replace("\n", " ")):
            try:
                out = json.loads(trozo, strict=False)
                if isinstance(out, dict):
                    return out
            except ValueError:
                continue
        lector = json.JSONDecoder(strict=False)
        for m in re.finditer(r"\{", t):
            try:
                out, _ = lector.raw_decode(t, m.start())
            except ValueError:
                continue
            if isinstance(out, dict):
                return out
    return None


MODELOS_OPENROUTER = "https://openrouter.ai/api/v1/models"
_cache_modelos = {}


def _autor(modelo):
    return str(modelo or "").split("/", 1)[0].strip().lower()


def modelos_gratis(p, n=3):
    """Para «modelo»: «auto» en OpenRouter: hasta n modelos gratis (`:free`) de texto, sin los
    autores de `excluir_autores` (en este proyecto, nada de Google) y por orden de
    `preferir_autores`. Se pide la lista una vez por ejecución (no hace falta clave)."""
    clave = (tuple(p.get("excluir_autores") or ()), tuple(p.get("preferir_autores") or ()))
    if clave in _cache_modelos:
        return _cache_modelos[clave]
    r = red.pedir(p.get("url_modelos") or MODELOS_OPENROUTER, timeout=30)
    try:
        datos = r.json().get("data") if r.ok else None
    except (ValueError, AttributeError):
        datos = None
    if not isinstance(datos, list):
        raise FalloIA(f"no se pudo leer la lista de modelos ({r.error or r.status})")
    excluir = {x.lower() for x in p.get("excluir_autores") or []}
    preferir = [x.lower() for x in p.get("preferir_autores") or []]
    valen = []
    for m in datos:
        mid = str((m or {}).get("id") or "")
        if not mid.endswith(":free") or "/" not in mid or _autor(mid) in excluir | {"openrouter"}:
            continue
        salida = ((m.get("architecture") or {}).get("output_modalities")) or ["text"]
        if "text" not in salida or int(m.get("context_length") or 0) < 32000:
            continue
        orden = preferir.index(_autor(mid)) if _autor(mid) in preferir else len(preferir)
        valen.append((orden, -int(m.get("context_length") or 0), mid))
    ids = [mid for _, _, mid in sorted(valen)[:n]]
    if not ids:
        raise FalloIA("no hay modelos gratis que valgan")
    _cache_modelos[clave] = ids
    return ids


def cupo_diario(texto):
    """¿El 429 dice que se acabó el cupo del día (y no el del minuto)? Google lo pone como «…PerDay…»."""
    return bool(re.search(r"per ?day|daily|por d[ií]a", str(texto or ""), re.I))


def _llamar(p, sistema, contenido):
    datos = {"model": p["modelo"], "temperature": 0.3, "max_tokens": p.get("max_tokens", 4000),
             "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": contenido}]}
    if p["modelo"] == "auto":
        ids = modelos_gratis(p)
        datos["model"], datos["models"] = ids[0], ids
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
        # Gemini gratis tiene tope por día (unas 20 peticiones en Flash): si es ese, no se insiste hasta mañana
        raise FalloIA("cupo del día agotado (429)" if cupo_diario(r.texto) else "cupo agotado (429)")
    if r.status == 404:
        raise FalloIA("modelo no disponible (HTTP 404)")
    if not r.ok:
        raise FalloIA(f"HTTP {r.status}")
    try:
        j = r.json()
        msg = j["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise FalloIA("respuesta con formato raro")
    # Nada de Google en ningún proveedor (también en las pasarelas como freellm, que pueden repartir a
    # cualquier modelo): por el autor, por el nombre y por la cabecera x-routed-via, como ya hace la visión.
    # Antes solo se miraba en los que tenían «excluir_autores» (Antigravity y Gemini, 20-dic). La única
    # excepción es la clave propia de Google AI Studio («permitir_google»), por decisión de Juan del 20-dic
    excluir = set() if p.get("permitir_google") else {x.lower() for x in p.get("excluir_autores") or ["google"]}
    quien = f"{j.get('model') or ''} {r.cabecera('x-routed-via') or ''}".lower()
    if (_autor(j.get("model")) in excluir
            or any(x in quien for x in excluir | ({"gemini", "gemma"} if "google" in excluir else set()))):
        raise FalloIA(f"respondió un modelo excluido ({j.get('model') or r.cabecera('x-routed-via')})")
    out = extraer_json(msg.get("content") or "")
    if out is None:
        for k in ("reasoning_content", "reasoning"):
            if isinstance(msg.get(k), str):
                out = extraer_json(msg[k])
                if out is not None:
                    break
    if out is None:
        raise FalloIA("respuesta sin JSON")
    print(f"[ia] {p.get('nombre')}{' (' + str(j.get('model')) + ')' if p['modelo'] == 'auto' else ''} "
          f"respondió en {seg} s")
    return out


def pedir(conf, sistema, contenido, ctx, validar=None, orden=None, max_tokens=None):
    """Prueba los proveedores en orden. `validar(out)` puede lanzar FalloIA para pasar al siguiente
    (por ejemplo, si responde en inglés). `ctx` guarda entre llamadas qué proveedor falló y cuándo
    se usó cada uno, para espaciar las llamadas (Groq limita tokens por minuto). `orden`: nombres de
    proveedor que van primero (el juez quiere siempre el mismo modelo, para que las notas se comparen)."""
    motivos = []
    lista = proveedores(conf)
    # Los de «solo_si_se_pide» (Gemini Flash: unas 20 peticiones al día) solo entran donde se piden por
    # nombre (el juez); nunca en el barrido de tramos ni en los títulos
    lista = [p for p in lista if not p.get("solo_si_se_pide") or (orden and p.get("nombre") in orden)]
    if orden:
        lista = sorted(lista, key=lambda p: orden.index(p.get("nombre")) if p.get("nombre") in orden else len(orden))
    if max_tokens:                                  # (el tope es por el cupo de Groq; los que razonan con un
        lista = [p if p.get("sin_tope_salida") else  # cupo grande, como Gemini, se quedan el suyo)
                 dict(p, max_tokens=min(int(p.get("max_tokens", max_tokens)), int(max_tokens))) for p in lista]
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
            try:
                out = _llamar(p, sistema, contenido)
            except FalloIA as e:
                # El proveedor que se pide expresamente (el juez, para que las notas se comparen) con el cupo
                # del minuto lleno: se espera una vez en vez de pasar a otro modelo (lo propuso Gemini). Con
                # Gemini, siempre: un reintento tras su pausa y, si vuelve el 429, ese modelo se da por gastado
                # (cada modelo tiene su cupo: los demás siguen)
                # (solo el primero pedido o un Gemini propio: los respaldos de la cola pasan sin esperar, que
                # si no Groq dormía 65 s y repetía la misma tanda que no le cabe; lo vio Gemini el 20-dic)
                reintenta = p.get("permitir_google") or (orden and nombre == orden[0])
                if not (reintenta and "429" in str(e)) or "del día" in str(e):
                    raise
                # Tras un 429 el minuto ya está lleno: como poco 20 s (la pausa de 5 s de Flash-Lite es para ir a
                # buen ritmo, no para recuperarse), y si no, un modelo de 500 al día se daría por gastado
                espera = min(65.0, max(20.0, float(p.get("separacion") or 30)))
                print(f"[ia] {nombre}: cupo del minuto lleno; espero {espera:.0f} s y lo intento otra vez")
                time.sleep(espera)
                ctx["ultima"][p.get("cupo") or nombre] = time.time()
                out = _llamar(p, sistema, contenido)
            if validar:
                validar(out)
            ctx.setdefault("usados", []).append(nombre)
            return out
        except FalloIA as e:
            motivos.append(f"{nombre}: {e}")
            print(f"[ia] {nombre}: {e}")
            red_caida = str(e).startswith(("sin conexión", "tiempo agotado", "se cortó"))
            fallos = ctx.setdefault("fallos_red", {})
            fallos[nombre] = fallos.get(nombre, 0) + 1 if red_caida else 0
            # No insistir en esta ejecución con un proveedor sin conexión o con la clave mal. La
            # pasarela (LXC de super-ia apagada) se da por caída al primer fallo de red, para no
            # esperar su tiempo máximo en cada tramo; los demás, al segundo seguido.
            clave_mal = str(e).startswith("clave rechazada")
            # Sin cupo hasta mañana o sin ese modelo: no se vuelve a pedir en esta ejecución
            sin_remedio = (str(e).startswith(("no hay modelos gratis", "cupo del día", "modelo no disponible"))
                           or (p.get("permitir_google") and "429" in str(e)))   # (ya se reintentó una vez)
            if clave_mal or (red_caida and (p.get("pasarela") or fallos[nombre] >= 2)) or sin_remedio:
                ctx["caidos"].add(nombre)
                if p.get("pasarela") and (red_caida or clave_mal):      # misma LXC y misma clave
                    ctx["caidos"].update(x.get("nombre") for x in lista if x.get("pasarela"))
                if p.get("permitir_google") and clave_mal:              # la misma clave de AI Studio
                    ctx["caidos"].update(x.get("nombre") for x in conf["ia"]["proveedores"]
                                         if x.get("permitir_google"))
    raise FalloIA("; ".join(motivos))
