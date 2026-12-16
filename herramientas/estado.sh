#!/usr/bin/env bash
# Trae o guarda el estado en la rama huérfana «estado» (un solo commit, como en los radares).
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
  elif [ "$codigo" = 2 ]; then
    echo "No hay rama «estado»: se empieza de cero"
    mkdir -p _estado && git -C _estado init -q -b estado && git -C _estado remote add origin "$REMOTO"
  else
    echo "::error::No se pudo leer la rama «estado» (código $codigo). No sigo para no perder el estado."
    exit 1
  fi
}

guardar() {
  [ -d _estado ] || exit 0
  cd _estado
  [ -f estado.json ] || exit 0
  git config user.name "shorts-bot"
  git config user.email "shorts-bot@users.noreply.github.com"
  git add -A estado.json
  # El análisis (con los subtítulos del juego) va a la caché de Actions, no a esta rama pública.
  git rm -r -q --cached --ignore-unmatch analisis >/dev/null
  if git rev-parse -q --verify HEAD >/dev/null; then
    git diff --cached --quiet && exit 0
    git commit -q --amend -m "estado"
  else
    git commit -q -m "estado"
  fi
  for i in 1 2 3 4 5; do
    git push -q -f origin HEAD:estado && exit 0
    echo "push falló (intento $i); reintento"
    sleep $((i * 5))
  done
  echo "::error::No se pudo guardar el estado"
  exit 1
}

"$1"
