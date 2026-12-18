#!/usr/bin/env python3
"""Mezcla a tres bandas de estado.json cuando dos trabajos lo guardan a la vez.

    python3 mezclar.py base.json mio.json suyo.json > mezclado.json

base = lo que había al empezar; mio = lo que deja este trabajo; suyo = lo que hay ahora en la rama.
Gana el lado que cambió algo. Si cambiaron los dos: los diccionarios se mezclan por clave, las
listas de ideas por su número «n», las demás listas se juntan, y en lo demás gana «mio».
"""
import json
import sys

FALTA = object()


def _es_lista_de_ideas(*listas):
    return all(isinstance(x, list) and all(isinstance(i, dict) and "n" in i for i in x) for x in listas)


def mezclar(base, mio, suyo):
    if mio == base:
        return suyo
    if suyo == base or suyo == mio:
        return mio
    if isinstance(mio, dict) and isinstance(suyo, dict):
        b = base if isinstance(base, dict) else {}
        out = {}
        for k in list(suyo) + [k for k in mio if k not in suyo] + [k for k in b if k not in suyo and k not in mio]:
            v = mezclar(b.get(k, FALTA), mio.get(k, FALTA), suyo.get(k, FALTA))
            if v is not FALTA:
                out[k] = v
        return out
    if isinstance(mio, list) and isinstance(suyo, list):
        b = base if isinstance(base, list) else []
        if _es_lista_de_ideas(mio, suyo, b):
            pb, pm, ps = ({i["n"]: i for i in x} for x in (b, mio, suyo))
            out = []
            for n in sorted(set(pm) | set(ps) | set(pb)):
                v = mezclar(pb.get(n, FALTA), pm.get(n, FALTA), ps.get(n, FALTA))
                if v is not FALTA:
                    out.append(v)
            return out
        return suyo + [x for x in mio if x not in suyo]
    return mio


def main():
    datos = []
    for ruta in sys.argv[1:4]:
        try:
            with open(ruta, encoding="utf-8") as f:
                datos.append(json.load(f))
        except (OSError, ValueError):
            datos.append({})
    json.dump(mezclar(*datos), sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
