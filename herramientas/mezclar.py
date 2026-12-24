#!/usr/bin/env python3
"""Mezcla a tres bandas de estado.json cuando dos trabajos lo guardan a la vez.

    python3 mezclar.py base.json mio.json suyo.json > mezclado.json

base = lo que había al empezar; mio = lo que deja este trabajo; suyo = lo que hay ahora en la rama.
Gana el lado que cambió algo. Si cambiaron los dos: los diccionarios se mezclan por clave, las
listas de ideas por su número «n», las listas tipo conjunto (gustos, avisos) se juntan, las fechas de
«latido» y «actualizado» se quedan con la más reciente, y en lo demás (también las listas con orden, como
los trozos o los momentos, que juntadas salían duplicadas) gana «mio».
Si «mio» o «suyo» no se pueden leer, falla: un «{}» haría creer que el otro lo borró todo.
"""
import json
import sys

FALTA = object()


def _es_lista_de_ideas(*listas):
    return all(isinstance(x, list) and all(isinstance(i, dict) and "n" in i for i in x) for x in listas)


MONOTONOS = {"offset"}   # contadores que solo crecen (offset de Telegram): gana el mayor
FECHAS_MAX = {"cron", "youtube", "principal", "actualizado", "youtube_bajada", "pausa_youtube_hasta"}   # fechas ISO que solo avanzan
LISTAS_CONJUNTO = {"si", "no", "avisos_yt", "avisos_choque", "cola_lote"}   # sin orden: se suman los añadidos de los dos


def mezclar(base, mio, suyo, clave=None):
    if mio == base:
        return suyo
    if suyo == base or suyo == mio:
        return mio
    if clave in MONOTONOS and isinstance(mio, int) and isinstance(suyo, int):
        return max(mio, suyo)
    if clave in FECHAS_MAX and isinstance(mio, str) and isinstance(suyo, str):
        return max(mio, suyo)
    # Gemini gastados del día de California: si los dos lados son del mismo día, se juntan; si no, el más nuevo
    if clave == "cuota_gemini" and (mio is FALTA or suyo is FALTA):
        # Un lado la quitó (no gastó nada hoy y borró la de ayer); el otro la guardó: vale si es de hoy o más nueva
        queda = suyo if mio is FALTA else mio
        dia_b = str((base or {}).get("dia_pt") or "") if isinstance(base, dict) else ""
        return queda if isinstance(queda, dict) and str(queda.get("dia_pt") or "") > dia_b else FALTA
    if clave == "cuota_gemini" and isinstance(mio, dict) and isinstance(suyo, dict):
        dm, ds = str(mio.get("dia_pt") or ""), str(suyo.get("dia_pt") or "")
        if dm != ds:
            return mio if dm > ds else suyo
        return {"dia_pt": dm, "agotados": sorted(set(mio.get("agotados") or []) | set(suyo.get("agotados") or []))}
    # «cola_lote» se borra entera al vaciarse: si un lado la quitó y el otro le añadió vídeos, la que falta cuenta
    # como vacía (antes ganaba «mio» y se perdían los añadidos del otro o volvían los ya lanzados; auditoría 20-dic)
    if (clave in LISTAS_CONJUNTO and (mio is FALTA or suyo is FALTA)
            and isinstance(mio if mio is not FALTA else suyo, list)):
        res = mezclar(base if isinstance(base, list) else [], [] if mio is FALTA else mio,
                      [] if suyo is FALTA else suyo, clave)
        return res if res else FALTA
    if isinstance(mio, dict) and isinstance(suyo, dict):
        b = base if isinstance(base, dict) else {}
        out = {}
        for k in list(suyo) + [k for k in mio if k not in suyo] + [k for k in b if k not in suyo and k not in mio]:
            v = mezclar(b.get(k, FALTA), mio.get(k, FALTA), suyo.get(k, FALTA), k)
            if v is not FALTA:
                out[k] = v
        return out
    if isinstance(mio, list) and isinstance(suyo, list):
        b = base if isinstance(base, list) else []
        if _es_lista_de_ideas(mio, suyo, b):
            pb, pm, ps = ({i["n"]: i for i in x} for x in (b, mio, suyo))
            out, extra = [], []
            for n in sorted(set(pm) | set(ps) | set(pb)):
                if n not in pb and n in pm and n in ps and any(
                        pm[n].get(k) != ps[n].get(k) for k in ("inicio", "fin", "priv")):   # («priv»: cifradas)
                    out.append(ps[n])                   # dos ideas nuevas distintas con el mismo número:
                    extra.append(dict(pm[n]))           # no se funden; la mía va al final con otro número
                    continue
                v = mezclar(pb.get(n, FALTA), pm.get(n, FALTA), ps.get(n, FALTA))
                if v is not FALTA:
                    out.append(v)
            for i in extra:
                i["n"] = max(x["n"] for x in out) + 1
                out.append(i)
            return out
        if clave not in LISTAS_CONJUNTO:
            return mio
        # Listas tipo conjunto: se respetan los borrados de cada lado y se suman los añadidos de ambos
        quitados_mios = [x for x in b if x not in mio]
        return [x for x in suyo if x not in quitados_mios] + [x for x in mio if x not in b and x not in suyo]
    return mio


def main():
    datos = []
    for k, ruta in enumerate(sys.argv[1:4]):
        try:
            with open(ruta, encoding="utf-8") as f:
                datos.append(json.load(f))
        except (OSError, ValueError) as ex:
            if k:                                   # base vacía vale (todo es nuevo); mio o suyo, no
                sys.exit(f"no puedo leer {ruta}: {ex}")
            datos.append({})
    json.dump(mezclar(*datos), sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
