#!/usr/bin/env bash
set -euo pipefail

ROLE="${1:-}"
if [[ -z "$ROLE" ]]; then
    echo "Uso: $0 <r_wan|r_bn|cli|srv|gen|api1|api2|lb>" >&2
    exit 1
fi

# 1. Aislar de Internet eliminando la ruta por defecto de Docker
ip route del default 2>/dev/null || true

# 2. Configurar rutas estáticas entre las 3 subredes (198.18.1, .2, .3 /24)
case "$ROLE" in
    r_wan)
        ip route replace 198.18.3.0/24 via 198.18.2.3
        ;;
    r_bn)
        ip route replace 198.18.1.0/24 via 198.18.2.2
        ;;
    cli|gen)
        ip route replace 198.18.2.0/24 via 198.18.1.2
        ip route replace 198.18.3.0/24 via 198.18.1.2
        ;;
    srv|api1|api2|lb)
        ip route replace 198.18.2.0/24 via 198.18.3.2
        ip route replace 198.18.1.0/24 via 198.18.3.2
        ;;
    *)
        echo "Rol desconocido: $ROLE" >&2
        exit 1
        ;;
esac

# 3. Desactivar offloads (GRO, GSO, TSO) en todas las interfaces no loopback
for iface in $(ip -o link show | awk -F': ' '{print $2}' | cut -d'@' -f1 | grep -v '^lo$'); do
    ethtool -K "$iface" gro off gso off tso off 2>/dev/null || true
done

# 3b. Ampliar límites de buffers TCP (hasta 4 MB) en cli y srv para T2–T5
if [[ "$ROLE" == "cli" || "$ROLE" == "srv" ]]; then
    sysctl -w net.ipv4.tcp_rmem="4096 131072 4194304" 2>/dev/null || true
    sysctl -w net.ipv4.tcp_wmem="4096 16384 4194304" 2>/dev/null || true
    sysctl -w net.core.rmem_max=4194304 2>/dev/null || true
    sysctl -w net.core.wmem_max=4194304 2>/dev/null || true
fi

echo "[$ROLE] Rutas configuradas y offloads desactivados."
ip route show

# 4. Proceso principal del contenedor
if [[ "$ROLE" == "srv" ]]; then
    # -J en el servidor habilita server_output_json cuando el cliente pasa --get-server-output
    iperf3 -s -p 5202 -J -D
    exec iperf3 -s -p 5201 -J
else
    exec sleep infinity
fi
