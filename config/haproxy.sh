#!/usr/bin/env bash
set -euo pipefail

# Configura y reinicia HAProxy dentro del contenedor `lb` para H5 (K=2 servidores).
# Uso: /config/haproxy.sh <random|roundrobin|leastconn|random2|central>

POLICY="${1:-}"
if [[ -z "$POLICY" ]]; then
    echo "Uso: $0 <random|roundrobin|leastconn|random2|central>" >&2
    exit 1
fi

MAXCONN_OPT=""
case "$POLICY" in
    random)
        BALANCE_LINE="balance random"
        ;;
    roundrobin)
        BALANCE_LINE="balance roundrobin"
        ;;
    leastconn)
        BALANCE_LINE="balance leastconn"
        ;;
    random2)
        BALANCE_LINE="balance random(2)"
        ;;
    central)
        BALANCE_LINE="balance leastconn"
        MAXCONN_OPT="maxconn 1"
        ;;
    *)
        echo "Política HAProxy desconocida: $POLICY" >&2
        exit 1
        ;;
esac

CFG="/tmp/haproxy.cfg"
PIDFILE="/tmp/haproxy.pid"

cat > "$CFG" <<EOF
global
    maxconn 4096
    nbthread 1

defaults
    mode http
    timeout connect 5s
    timeout client  60s
    timeout server  60s
    timeout queue   60s
    option http-keep-alive

frontend http_in
    bind *:8000
    default_backend apis

backend apis
    ${BALANCE_LINE}
    server api1 198.18.3.11:8000 ${MAXCONN_OPT}
    server api2 198.18.3.12:8000 ${MAXCONN_OPT}
EOF

if [[ -f "$PIDFILE" ]]; then
    OLD_PID="$(cat "$PIDFILE" 2>/dev/null || true)"
    if [[ -n "$OLD_PID" ]]; then
        kill "$OLD_PID" 2>/dev/null || true
        sleep 0.2
    fi
fi

haproxy -f "$CFG" -D -p "$PIDFILE"
echo "[lb] HAProxy iniciado con política: $POLICY"
