#!/usr/bin/env bash
# Instala lo que necesita el análisis en el runner de GitHub. Reintenta si el espejo de Ubuntu
# va lento o falla (cada intento con su límite de tiempo, para no quedarse colgado).
set -u
paquetes="ffmpeg tesseract-ocr tesseract-ocr-spa fonts-dejavu-core"
# Los repositorios de terceros que trae la imagen de GitHub (packages.microsoft.com) no hacen falta y, si fallan,
# tumban «apt-get update» entero (21-dic-2026: 403 y «is no longer signed» en Ubuntu 26.04): fuera antes de empezar.
for f in /etc/apt/sources.list.d/*; do
  if [ -f "$f" ] && grep -q "packages.microsoft.com" "$f"; then sudo rm -f "$f"; fi
done
for intento in 1 2 3; do
  # (si «update» se queja de otro repositorio, se intenta igual instalar con las listas de Ubuntu que sí bajaron)
  timeout 300 sudo apt-get update -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=30 ||
    echo "apt-get update con errores (intento $intento); pruebo a instalar igual"
  if timeout 420 sudo apt-get install -y -qq -o Acquire::Retries=3 -o Acquire::http::Timeout=30 $paquetes >/dev/null; then
    break
  fi
  echo "apt falló (intento $intento); reintento en 20 s"
  sleep 20
  [ "$intento" = 3 ] && exit 1
done
for intento in 1 2 3; do
  # Lo de requirements.txt, con versión y hash; yt-dlp siempre al día: YouTube cambia a menudo y las versiones viejas dejan de bajar
  timeout 300 python -m pip install -q -r requirements.txt && \
    timeout 300 python -m pip install -q -U "yt-dlp[default,curl-cffi]" && \
    timeout 300 python -m pip install -q "bgutil-ytdlp-pot-provider==2.0.2" && exit 0   # (versión probada el 21-dic)
  echo "pip falló (intento $intento); reintento en 20 s"
  sleep 20
done
exit 1
