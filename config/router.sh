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

echo "[$ROLE] Rutas configuradas y offloads desactivados."
ip route show

# 4. Proceso principal del contenedor
if [[ "$ROLE" == "srv" ]]; then
    exec iperf3 -s
else
    exec sleep infinity
fi
