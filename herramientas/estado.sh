#!/usr/bin/env bash
# Trae o guarda el estado en la rama «estado». Guarda historial (un commit por cambio) y, si otro
# trabajo guardó entre medias (p. ej. el de /directo), mezcla los dos con herramientas/mezclar.py.
#   bash herramientas/estado.sh traer
#   bash herramientas/estado.sh guardar
set -euo pipefail
REMOTO="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"

traer() {
  set +e
  git ls-remote --exit-code --heads "$REMOTO" estado >/dev/null 2>&1
  local codigo=$?
  set -e
  rm -rf _estado
  if [ "$codigo" = 0 ]; then
    git clone -q --depth 1 --branch estado "$REMOTO" _estado
    cp _estado/estado.json _estado/.base.json 2>/dev/null || echo '{}' > _estado/.base.json
  elif [ "$codigo" = 2 ]; then
    echo "No hay rama «estado»: se empieza de cero"
    mkdir -p _estado && git -C _estado init -q -b estado && git -C _estado remote add origin "$REMOTO"
    echo '{}' > _estado/.base.json
  else
    echo "::error::No se pudo leer la rama «estado» (código $codigo). No sigo para no perder el estado."
    exit 1
  fi
}

guardar() {
  [ -d _estado ] || exit 0
  cd _estado
  [ -f estado.json ] || exit 0
  python3 -c 'import json,sys; json.load(open("estado.json"))' || { echo "::error::estado.json no es JSON válido; no lo guardo"; exit 1; }
  git config user.name "shorts-bot"
  git config user.email "shorts-bot@users.noreply.github.com"
  git add estado.json
  # El análisis (con los subtítulos del juego) va a la caché de Actions, no a esta rama pública.
  git rm -r -q --cached --ignore-unmatch analisis >/dev/null
  if git rev-parse -q --verify HEAD >/dev/null; then
    git diff --cached --quiet && exit 0
  fi
  git commit -q -m "estado"
  for i in 1 2 3 4 5 6; do
    if git push -q origin HEAD:estado 2>/dev/null; then
      cp estado.json .base.json
      exit 0
    fi
    echo "Otro trabajo guardó el estado entre medias: mezclo (intento $i)"
    sleep $((i * 3))
    git fetch -q --depth 1 origin estado || continue
    git show FETCH_HEAD:estado.json > .suyo.json 2>/dev/null || echo '{}' > .suyo.json
    python3 "$OLDPWD/herramientas/mezclar.py" .base.json estado.json .suyo.json > .mezcla.json
    mv .mezcla.json estado.json
    cp .suyo.json .base.json
    git reset -q --soft FETCH_HEAD
    git add estado.json
    git diff --cached --quiet || git commit -q -m "estado (mezclado)"
  done
  echo "::error::No se pudo guardar el estado"
  exit 1
}

"$1"
