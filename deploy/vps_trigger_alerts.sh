#!/bin/bash
# deploy/vps_trigger_alerts.sh — corre en el VPS vía crontab (cada hora a HH:05).
# Dispara alert_production.yml por workflow_dispatch en los slots 4H UTC
# (00/04/08/12/16/20), porque el cron programado de GitHub saltea/demora corridas
# (nov 2026: de 5 a 1 corrida/día). El chequeo de hora UTC lo hace este script,
# no el crontab, para no depender del timezone del VPS.
#
# Token: fine-grained PAT, solo repo ronaldfj/crypto-price-alerts, permiso
# "Actions: Read and write". Archivo 600 en $TOKEN_FILE. Nunca en el repo.
#
# Uso: vps_trigger_alerts.sh          → dispara solo si es slot 4H UTC
#      vps_trigger_alerts.sh --now    → dispara ya (prueba)
set -u
REPO="ronaldfj/crypto-price-alerts"
WORKFLOW="alert_production.yml"
TOKEN_FILE="/root/.config/crypto-alerts/gh_token"
LOG="/var/log/crypto-alerts-trigger.log"

log() { echo "$(date -u '+%Y-%m-%d %H:%M:%S UTC') $*" >> "$LOG"; }

hour=$(date -u +%H)
if [ "${1:-}" != "--now" ] && [ $((10#$hour % 4)) -ne 0 ]; then
    exit 0
fi

if [ ! -r "$TOKEN_FILE" ]; then
    log "ERROR: falta $TOKEN_FILE"
    exit 1
fi

code=$(curl -sS -o /tmp/crypto-alerts-trigger.out -w '%{http_code}' --max-time 30 \
    -X POST \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer $(cat "$TOKEN_FILE")" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW/dispatches" \
    -d '{"ref":"main"}')

if [ "$code" = "204" ]; then
    log "OK dispatch (slot ${hour}h UTC)"
else
    log "ERROR dispatch http=$code: $(tr -d "\n" < /tmp/crypto-alerts-trigger.out | head -c 300)"
    exit 1
fi
