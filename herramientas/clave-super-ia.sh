#!/bin/sh
# Crea en super-ia (LXC 118) una clave propia para directo-a-shorts, con su propio cupo, para no
# gastar el de los radares (radar-scene y Ofertas comparten 20/min y 300/día).
#
# Copia la entrada de la clave de los bots (${GH_ACTIONS_KEY}) en uniapi/api.yaml como ${SHORTS_KEY},
# con rol «shorts» y cupo 20/min y 800/día; la pasa a uni-api en el override y la guarda en .env.
# Hace copia de los tres archivos, recrea uni-api, prueba las dos claves y, si algo falla, lo deja
# todo como estaba. Se puede repetir: si la clave ya existe, solo la prueba.
#
# Uso, en la consola de la LXC 118 (Proxmox › 118 › Console):
#   curl -fsSL https://raw.githubusercontent.com/cacharrearconjuan/directo-a-shorts/main/herramientas/clave-super-ia.sh -o /root/clave-shorts.sh && sh /root/clave-shorts.sh
set -u
DIR=/opt/super-ia
ENV="$DIR/.env"
YAML="$DIR/uniapi/api.yaml"
OVR="$DIR/docker-compose.override.yml"
URL=http://127.0.0.1:8001/v1/chat/completions
CUPO="20/min,800/day"

fallo() { echo "❌ $*"; exit 1; }
[ "$(id -u)" = 0 ] || fallo "Hay que ejecutarlo como root"
[ -f "$ENV" ] || fallo "No encuentro $ENV (¿es la LXC 118?)"
[ -f "$YAML" ] || fallo "No encuentro $YAML"
[ -f "$OVR" ] || fallo "No encuentro $OVR"
command -v curl >/dev/null || fallo "Falta curl (apk add curl)"
if docker compose version >/dev/null 2>&1; then DC="docker compose"; else DC="docker-compose"; fi

# api.yaml no lleva las claves escritas: lleva ${VARIABLE}, que Docker rellena desde .env a través
# del docker-compose.override.yml. La clave nueva va igual: SHORTS_KEY en los tres sitios.
leer() { grep -E "^$1=" "$ENV" | tail -n1 | cut -d= -f2- | tr -d "\"' \r"; }
GH=$(leer GH_ACTIONS_KEY)
[ -n "$GH" ] || fallo "No hay GH_ACTIONS_KEY en $ENV"
grep -qF '${GH_ACTIONS_KEY}' "$YAML" || fallo 'No encuentro ${GH_ACTIONS_KEY} en api.yaml: no toco nada'
grep -q 'GH_ACTIONS_KEY=\${GH_ACTIONS_KEY' "$OVR" || fallo "No encuentro GH_ACTIONS_KEY en el override: no toco nada"

probar() {  # $1 = clave → código HTTP de una petición pequeña a freellm
  curl -s -o /tmp/clave-shorts-resp.txt -w '%{http_code}' -m 90 "$URL" \
    -H "Authorization: Bearer $1" -H 'Content-Type: application/json' \
    -d '{"model":"freellm","messages":[{"role":"user","content":"Responde solo: hola"}],"max_tokens":20}'
}

recrear() { (cd "$DIR" && $DC up -d >/tmp/clave-shorts-compose.txt 2>&1) || { cat /tmp/clave-shorts-compose.txt; return 1; }; sleep 15; }

NUEVA=$(leer SHORTS_KEY)
FECHA=$(date +%Y%m%d-%H%M%S)
if [ -n "$NUEVA" ] && grep -qF '${SHORTS_KEY}' "$YAML" && grep -q 'SHORTS_KEY=' "$OVR"; then
  echo "ℹ️  La clave de directo-a-shorts ya existe; solo la pruebo."
else
  NUEVA="sk-shorts-$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  for f in "$YAML" "$OVR" "$ENV"; do cp -p "$f" "/root/$(basename "$f").antes-clave-shorts-$FECHA" || fallo "No pude copiar $f"; done
  COPIAS=1
  echo "💾 Copias en /root/*.antes-clave-shorts-$FECHA"

  # 1) api.yaml: copia del bloque de la clave de los bots con ${SHORTS_KEY}, rol shorts y su cupo
  awk -v cupo="$CUPO" '
    { l[NR] = $0 }
    END {
      for (i = 1; i <= NR; i++) if (index(l[i], "${GH_ACTIONS_KEY}") && l[i] ~ /api:/) { s = i; break }
      if (!s) exit 3
      match(l[s], /^ */); ind = RLENGTH; e = s
      for (j = s + 1; j <= NR; j++) {
        if (l[j] ~ /^[[:space:]]*$/) { e = j; continue }
        match(l[j], /^ */); if (RLENGTH > ind) e = j; else break
      }
      while (e > s && l[e] ~ /^[[:space:]]*$/) e--
      for (i = 1; i <= e; i++) print l[i]
      print ""
      printf "%" ind "s# Clave 3: solo directo-a-shorts (Shorts de Directo con Juan), con su propio cupo.\n", ""
      for (i = s; i <= e; i++) {
        x = l[i]
        if (i == s) sub(/\$\{GH_ACTIONS_KEY\}/, "${SHORTS_KEY}", x)
        if (x ~ /role:/) sub(/role:.*/, "role: shorts", x)
        if (x ~ /rate_limit:/) sub(/rate_limit:.*/, "rate_limit: " cupo, x)
        print x
      }
      for (i = e + 1; i <= NR; i++) print l[i]
    }' "/root/api.yaml.antes-clave-shorts-$FECHA" > /tmp/api.yaml.nuevo || fallo "No pude preparar api.yaml (no he tocado nada)"

  # 2) override: pasar SHORTS_KEY a uni-api, justo debajo de GH_ACTIONS_KEY
  awk '{ print }
       /GH_ACTIONS_KEY=\$\{GH_ACTIONS_KEY/ { match($0, /^ */); printf "%" RLENGTH "s- SHORTS_KEY=${SHORTS_KEY:?falta SHORTS_KEY en .env}\n", "" }' \
    "/root/$(basename "$OVR").antes-clave-shorts-$FECHA" > /tmp/override.nuevo || fallo "No pude preparar el override"

  # 3) .env
  printf 'SHORTS_KEY=%s\n' "$NUEVA" >> "$ENV"
  chmod 600 "$ENV"
  cat /tmp/api.yaml.nuevo > "$YAML"
  cat /tmp/override.nuevo > "$OVR"
  rm -f /tmp/api.yaml.nuevo /tmp/override.nuevo
  echo "✍️  Clave añadida (rol shorts, cupo $CUPO). Recreo uni-api para que la lea…"
fi

restaurar() {
  if [ -n "${COPIAS:-}" ]; then
    cat "/root/api.yaml.antes-clave-shorts-$FECHA" > "$YAML"
    cat "/root/$(basename "$OVR").antes-clave-shorts-$FECHA" > "$OVR"
    cat "/root/.env.antes-clave-shorts-$FECHA" > "$ENV"; chmod 600 "$ENV"
    recrear >/dev/null 2>&1
    echo "↩️  Todo devuelto a como estaba"
  fi
}

if [ -n "${COPIAS:-}" ]; then
  recrear || { restaurar; fallo "docker compose no aceptó el cambio (arriba, el motivo)"; }
fi
codigo=$(probar "$NUEVA")
viejo=$(probar "$GH")
echo "🧪 Clave nueva: HTTP $codigo · clave de los bots: HTTP $viejo (429 = cupo de hoy gastado, la clave vale)"
if [ "$codigo" != 200 ] || { [ "$viejo" != 200 ] && [ "$viejo" != 429 ]; }; then
  head -c 300 /tmp/clave-shorts-resp.txt; echo
  restaurar
  fallo "Algo no fue bien: pásale a Claude estas líneas (sin claves)"
fi
rm -f /tmp/clave-shorts-resp.txt /tmp/clave-shorts-compose.txt

echo
echo "✅ Lista. Copia esta clave (solo para GitHub, no la pegues en el chat):"
echo
echo "$NUEVA"
echo
echo "GitHub › cacharrearconjuan/directo-a-shorts › Settings › Secrets and variables › Actions"
echo "› SUPER_IA_KEY › Update secret (el lápiz) › pega la clave › Update secret."
echo "Los radares siguen con su clave de siempre; no hay que tocarlos."
