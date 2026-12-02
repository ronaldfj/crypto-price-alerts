#!/bin/bash
# deploy/install_vps_trigger.sh — correr DESDE TU MAC (no en el VPS).
# Instala deploy/vps_trigger_alerts.sh en el VPS + crontab horario a HH:05,
# guarda el token (600) y hace un dispatch de prueba.
#
# Antes: crear un fine-grained PAT en https://github.com/settings/personal-access-tokens/new
#   - Repository access: Only select repositories → crypto-price-alerts
#   - Permissions → Repository → Actions: Read and write (nada más)
#
# Uso: bash deploy/install_vps_trigger.sh
set -euo pipefail
HOST="root@107.150.20.174"
KEY="$HOME/.ssh/vps_new"
REPO="ronaldfj/crypto-price-alerts"
DIR="$(cd "$(dirname "$0")" && pwd)"
CTL="/tmp/ssh-crypto-alerts-$$"
SSH=(ssh -i "$KEY" -o ControlMaster=auto -o ControlPath="$CTL" -o ControlPersist=120)

read -rsp "Pegá el fine-grained token (no se muestra): " TOKEN; echo
[ -n "$TOKEN" ] || { echo "Token vacío"; exit 1; }

# Validar el token antes de tocar el VPS (lectura del workflow = permiso Actions)
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" \
  "https://api.github.com/repos/$REPO/actions/workflows/alert_production.yml")
[ "$code" = "200" ] || { echo "❌ El token no puede leer el workflow (http $code). Revisá repo + permiso Actions."; exit 1; }
echo "✅ Token válido para $REPO"

echo "Conectando al VPS (te va a pedir la passphrase de $KEY una vez)…"
"${SSH[@]}" "$HOST" 'mkdir -p /root/crypto-alerts-trigger && umask 077 && mkdir -p /root/.config/crypto-alerts'
"${SSH[@]}" "$HOST" 'cat > /root/crypto-alerts-trigger/vps_trigger_alerts.sh && chmod 700 /root/crypto-alerts-trigger/vps_trigger_alerts.sh' \
  < "$DIR/vps_trigger_alerts.sh"
# Token por stdin (nunca en argv/historial)
printf '%s' "$TOKEN" | "${SSH[@]}" "$HOST" 'umask 077; cat > /root/.config/crypto-alerts/gh_token'
unset TOKEN

# Crontab idempotente: reemplaza cualquier línea previa del trigger
"${SSH[@]}" "$HOST" '(crontab -l 2>/dev/null | grep -v vps_trigger_alerts.sh; echo "5 * * * * /root/crypto-alerts-trigger/vps_trigger_alerts.sh") | crontab - && crontab -l | grep vps_trigger_alerts.sh'

echo "Dispatch de prueba (dispara un escaneo real ahora)…"
"${SSH[@]}" "$HOST" '/root/crypto-alerts-trigger/vps_trigger_alerts.sh --now; tail -1 /var/log/crypto-alerts-trigger.log'
"${SSH[@]}" -O exit "$HOST" 2>/dev/null || true

echo
echo "✅ Listo. Verificá la corrida: gh run list --workflow alert_production.yml --limit 3"
