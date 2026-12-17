#!/bin/sh
# Crea en super-ia (LXC 118) una clave propia para directo-a-shorts, con su propio cupo, para no
# gastar el de los radares (radar-scene y Ofertas comparten 20/min y 300/día).
#
# Copia la entrada de la clave de los bots (GH_ACTIONS_KEY) en uniapi/api.yaml con otra clave,
# rol «shorts» y cupo 20/min y 800/día. Hace copia de seguridad, prueba las dos claves y, si algo
# falla, deja api.yaml como estaba. Se puede repetir: si la clave ya existe, solo la prueba.
#
# Uso, en la consola de la LXC 118 (Proxmox › 118 › Console):
#   curl -fsSL https://raw.githubusercontent.com/cacharrearconjuan/directo-a-shorts/main/herramientas/clave-super-ia.sh -o /root/clave-shorts.sh && sh /root/clave-shorts.sh
set -u
DIR=/opt/super-ia
ENV="$DIR/.env"
YAML="$DIR/uniapi/api.yaml"
URL=http://127.0.0.1:8001/v1/chat/completions
CUPO="20/min,800/day"

fallo() { echo "❌ $*"; exit 1; }
[ "$(id -u)" = 0 ] || fallo "Hay que ejecutarlo como root"
[ -f "$ENV" ] || fallo "No encuentro $ENV (¿es la LXC 118?)"
[ -f "$YAML" ] || fallo "No encuentro $YAML"
command -v curl >/dev/null || fallo "Falta curl (apk add curl)"

leer() { grep -E "^$1=" "$ENV" | tail -n1 | cut -d= -f2- | tr -d "\"' \r"; }
GH=$(leer GH_ACTIONS_KEY)
[ -n "$GH" ] || fallo "No hay GH_ACTIONS_KEY en $ENV"
grep -qF "$GH" "$YAML" || fallo "La clave de los bots no está en api.yaml: no toco nada"

probar() {  # $1 = clave → código HTTP de una petición pequeña a freellm
  curl -s -o /tmp/clave-shorts-resp.txt -w '%{http_code}' -m 90 "$URL" \
    -H "Authorization: Bearer $1" -H 'Content-Type: application/json' \
    -d '{"model":"freellm","messages":[{"role":"user","content":"Responde solo: hola"}],"max_tokens":20}'
}

NUEVA=$(leer SHORTS_KEY)
if [ -n "$NUEVA" ] && grep -qF "$NUEVA" "$YAML"; then
  echo "ℹ️  La clave de directo-a-shorts ya existe; solo la pruebo."
else
  NUEVA="sk-shorts-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  COPIA="/root/api.yaml.antes-clave-shorts-$(date +%Y%m%d-%H%M%S)"
  cp -p "$YAML" "$COPIA" || fallo "No pude hacer la copia de seguridad"
  echo "💾 Copia de api.yaml en $COPIA"
  awk -v vieja="$GH" -v nueva="$NUEVA" -v cupo="$CUPO" '
    { l[NR] = $0 }
    END {
      for (i = 1; i <= NR; i++) if (index(l[i], vieja) && l[i] ~ /api:/) { s = i; break }
      if (!s) exit 3
      match(l[s], /^ */); ind = RLENGTH; e = s
      for (j = s + 1; j <= NR; j++) {
        if (l[j] ~ /^[[:space:]]*$/) { e = j; continue }
        match(l[j], /^ */); if (RLENGTH > ind) e = j; else break
      }
      while (e > s && l[e] ~ /^[[:space:]]*$/) e--
      for (i = 1; i <= e; i++) print l[i]
      cupo_puesto = 0
      for (i = s; i <= e; i++) {
        x = l[i]
        if (i == s) { p = index(x, vieja); x = substr(x, 1, p - 1) nueva substr(x, p + length(vieja)) }
        if (x ~ /role:/) sub(/role:.*/, "role: shorts", x)
        if (x ~ /rate_limit:/) { sub(/rate_limit:.*/, "rate_limit: " cupo, x); cupo_puesto = 1 }
        print x
      }
      for (i = e + 1; i <= NR; i++) print l[i]
      if (!cupo_puesto) exit 4
    }' "$COPIA" > "$YAML.nuevo"
  r=$?
  if [ $r -ne 0 ] && [ $r -ne 4 ]; then rm -f "$YAML.nuevo"; fallo "No encontré el bloque de la clave de los bots (no he tocado nada)"; fi
  [ $r -eq 4 ] && echo "⚠️  La clave de los bots no tenía rate_limit: la nueva queda sin tope propio"
  cat "$YAML.nuevo" > "$YAML" && rm -f "$YAML.nuevo"
  echo "✍️  Clave añadida a api.yaml (rol shorts, cupo $CUPO)"
  sleep 8
fi

restaurar() {
  if [ -n "${COPIA:-}" ]; then
    cat "$COPIA" > "$YAML"
    docker restart uni-api >/dev/null 2>&1
    echo "↩️  api.yaml devuelto a como estaba y uni-api reiniciado"
  fi
}

codigo=$(probar "$NUEVA")
if [ "$codigo" = 401 ] || [ "$codigo" = 403 ]; then
  echo "🔄 uni-api aún no la conoce: lo reinicio"
  docker restart uni-api >/dev/null 2>&1; sleep 12
  codigo=$(probar "$NUEVA")
fi
viejo=$(probar "$GH")
echo "🧪 Clave nueva: HTTP $codigo · clave de los bots: HTTP $viejo (429 = cupo de hoy gastado, la clave vale)"
if [ "$codigo" != 200 ] || { [ "$viejo" != 200 ] && [ "$viejo" != 429 ]; }; then
  head -c 300 /tmp/clave-shorts-resp.txt; echo
  restaurar
  fallo "Algo no fue bien: pásale a Claude estas líneas (sin claves)"
fi

if grep -q '^SHORTS_KEY=' "$ENV"; then
  sed -i "s|^SHORTS_KEY=.*|SHORTS_KEY=$NUEVA|" "$ENV"
else
  printf 'SHORTS_KEY=%s\n' "$NUEVA" >> "$ENV"
fi
chmod 600 "$ENV"
rm -f /tmp/clave-shorts-resp.txt

echo
echo "✅ Lista. Copia esta clave (solo para GitHub, no la pegues en el chat):"
echo
echo "$NUEVA"
echo
echo "GitHub › cacharrearconjuan/directo-a-shorts › Settings › Secrets and variables › Actions"
echo "› SUPER_IA_KEY › Update secret (el lápiz) › pega la clave › Update secret."
echo "Los radares siguen con su clave de siempre; no hay que tocarlos."
