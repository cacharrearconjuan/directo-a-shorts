"""¿Está en inglés? Detector sencillo por palabras vacías: suficiente para que a Telegram
solo lleguen textos en castellano (los nombres de repos y términos como payload o FPKG no cuentan)."""
import re

_EN = set("""the and for with to of is are be was were been this that these those it its from by on in an as at
now added adds fixed fixes fix support supports supported new update updated updates improved improve improves
removed remove when will can could you your using used into more less all only not other which while
also have had should would there their they then than after before about first some any each""".split())
_ES = set("""el la los las de del y que en para con por se un una unos unas es son al lo como más ahora añade
añadido añadidos añadida corrige corregido mejora mejoras soporte nuevo nueva nuevos nuevas cuando puede pueden
sin sobre su sus también ya este esta estos estas ese esa hay muy desde hasta tu tus le les ha han""".split())
# Frases cortas de changelog en inglés («Initial release», «Bug fixes», «Updated README»)
_CORTAS_EN = _EN | set("""initial release bug bugs minor changes changelog cleanup refactor typo typos readme
docs crash crashes beta""".split())
# Verbos con los que empieza una línea de changelog en inglés («Initial beta release», «Fix crash»)
_VERBOS_EN = set("""add added adds fix fixed fixes update updated updates remove removed improve improved
initial bump bumped refactor refactored new now support supports""".split())
_EN_CLARO = _EN - {"fix"}          # «fix» se usa tal cual en castellano técnico («Arregla fix…»)
_PALABRA = re.compile(r"[a-záéíóúüñ']+")
_ACENTOS = re.compile(r"[áéíóúñ¿¡]")


_CITAS = re.compile(r"«[^»]*»|\"[^\"]*\"|“[^”]*”|\([^)]*\)")


def es_ingles(texto):
    t = str(texto or "").lower()
    # Nombres propios entre comillas o paréntesis («The Last of Us», (Like New)): si fuera queda una
    # frase de verdad, se juzga solo lo de fuera
    fuera = _CITAS.sub(" ", t)
    if fuera != t and len(_PALABRA.findall(fuera)) >= 3:
        t = fuera
    palabras = _PALABRA.findall(t)
    if len(palabras) <= 3:
        # Frase corta: inglés solo si no hay nada de castellano y o bien empieza por un verbo de
        # changelog en inglés, o bien todas sus palabras son típicas de changelog («Bug fixes»).
        # Así «Arregla bug», «Ver README» o «No funciona» no se toman por inglés.
        if not palabras or _ACENTOS.search(t) or any(w in _ES for w in palabras):
            return False
        return (palabras[0] in _VERBOS_EN or any(w in _EN_CLARO for w in palabras)
                or all(w in _CORTAS_EN for w in palabras))
    en = sum(w in _EN for w in palabras)
    es = sum(w in _ES for w in palabras)
    if _ACENTOS.search(t):
        es += 1
    if es == 0:
        return en >= 2       # 7-dic: «Adaptador USB-C plug and play» no es inglés por un «and»
    return en >= 2 and en > es * 1.5


def textos(obj, minimo=4):
    """Todas las cadenas de un JSON con al menos `minimo` palabras."""
    if isinstance(obj, str):
        return [obj] if len(_PALABRA.findall(obj.lower())) >= minimo else []
    if isinstance(obj, dict):
        return [t for v in obj.values() for t in textos(v, minimo)]
    if isinstance(obj, list):
        return [t for v in obj for t in textos(v, minimo)]
    return []


def respuesta_en_ingles(obj):
    """True si al menos un tercio de los textos de la respuesta de la IA está en inglés."""
    ts = textos(obj)
    if not ts:
        return False
    malos = sum(es_ingles(t) for t in ts)
    if len(ts) <= 2:
        return malos == len(ts)          # con 1-2 textos, todos (un falso positivo no tira la respuesta)
    return malos >= max(2, len(ts) / 3)


def solo_castellano(lista):
    return [x for x in (lista or []) if x and not es_ingles(x)]
