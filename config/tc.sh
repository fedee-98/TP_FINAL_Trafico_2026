#!/usr/bin/env bash
set -euo pipefail

# Detecta la interfaz asociada a un prefijo IPv4 (e.g. "198.18.1.")
find_iface_by_prefix() {
    local prefix="$1"
    ip -o -4 addr show | awk -v p="$prefix" '$4 ~ ("^" p) {print $2; exit}'
}

clear_all_qdiscs() {
    for iface in $(ip -o link show | awk -F': ' '{print $2}' | cut -d'@' -f1 | grep -v '^lo$'); do
        tc qdisc del dev "$iface" root 2>/dev/null || true
    done
}

cmd="${1:-}"
shift || true

case "$cmd" in
    reset)
        clear_all_qdiscs
        ;;

    show)
        tc -s -j qdisc show
        ;;

    netem)
        # Se ejecuta dentro de r_wan
        rtt="0"
        jitter="0"
        loss="0"
        limit="100000"
        force_netem="0"

        while [[ $# -gt 0 ]]; do
            case "$1" in
                --rtt) rtt="$2"; shift 2 ;;
                --jitter) jitter="$2"; shift 2 ;;
                --loss) loss="$2"; shift 2 ;;
                --limit) limit="$2"; shift 2 ;;
                --force-netem) force_netem="1"; shift ;;
                *) echo "Opción desconocida para netem: $1" >&2; exit 1 ;;
            esac
        done

        if_acc="$(find_iface_by_prefix '198\.18\.1\.')"
        if_core="$(find_iface_by_prefix '198\.18\.2\.')"
        if [[ -z "$if_acc" || -z "$if_core" ]]; then
            echo "No se encontraron interfaces net_acc/net_core (¿estás en r_wan?)" >&2
            exit 1
        fi

        tc qdisc del dev "$if_acc" root 2>/dev/null || true
        tc qdisc del dev "$if_core" root 2>/dev/null || true

        has_rtt=$(awk -v r="$rtt" 'BEGIN { print (r+0 > 0) ? 1 : 0 }')
        has_jitter=$(awk -v j="$jitter" 'BEGIN { print (j+0 > 0) ? 1 : 0 }')
        has_loss=$(awk -v l="$loss" 'BEGIN { print (l+0 > 0) ? 1 : 0 }')

        if [[ "$has_rtt" == "0" && "$has_jitter" == "0" && "$has_loss" == "0" && "$force_netem" == "0" ]]; then
            exit 0
        fi

        half_rtt=$(awk -v r="$rtt" 'BEGIN { printf "%.3f", (r+0)/2.0 }')

        # Sentido cli -> srv (salida de r_wan hacia net_core): solo delay/jitter, sin pérdida
        if [[ "$has_rtt" == "1" || "$has_jitter" == "1" || "$force_netem" == "1" ]]; then
            if [[ "$has_jitter" == "1" ]]; then
                tc qdisc replace dev "$if_core" root netem \
                    delay "${half_rtt}ms" "${jitter}ms" distribution normal \
                    limit "$limit"
            else
                tc qdisc replace dev "$if_core" root netem \
                    delay "${half_rtt}ms" \
                    limit "$limit"
            fi
        fi

        # Sentido srv -> cli (salida de r_wan hacia net_acc): delay/jitter + pérdida de datos
        args_acc=()
        if [[ "$has_rtt" == "1" || "$has_jitter" == "1" || "$force_netem" == "1" ]]; then
            if [[ "$has_jitter" == "1" ]]; then
                args_acc+=(delay "${half_rtt}ms" "${jitter}ms" distribution normal)
            else
                args_acc+=(delay "${half_rtt}ms")
            fi
        fi
        if [[ "$has_loss" == "1" ]]; then
            args_acc+=(loss "${loss}%")
        fi
        args_acc+=(limit "$limit")

        tc qdisc replace dev "$if_acc" root netem "${args_acc[@]}"
        ;;

    tbf)
        # Se ejecuta dentro de r_bn (salida hacia r_wan en net_core)
        rate=""
        limit=""
        burst=""

        while [[ $# -gt 0 ]]; do
            case "$1" in
                --rate) rate="$2"; shift 2 ;;
                --limit) limit="$2"; shift 2 ;;
                --burst) burst="$2"; shift 2 ;;
                *) echo "Opción desconocida para tbf: $1" >&2; exit 1 ;;
            esac
        done

        if [[ -z "$rate" || -z "$limit" ]]; then
            echo "Uso: $0 tbf --rate <Mbit> --limit <bytes> [--burst <bytes>]" >&2
            exit 1
        fi

        if_core="$(find_iface_by_prefix '198\.18\.2\.')"
        if [[ -z "$if_core" ]]; then
            echo "No se encontró interfaz net_core (¿estás en r_bn?)" >&2
            exit 1
        fi

        if [[ -z "$burst" ]]; then
            burst=$(awk -v lim="$limit" 'BEGIN {
                b = 16000;
                if (lim < 32000) b = int(lim / 2);
                if (b < 3200) b = 3200;
                printf "%d", b;
            }')
        fi

        tc qdisc del dev "$if_core" root 2>/dev/null || true
        tc qdisc replace dev "$if_core" root tbf \
            rate "${rate}mbit" \
            burst "${burst}" \
            limit "${limit}"
        ;;

    *)
        echo "Uso: $0 <reset|show|netem|tbf> [opciones]" >&2
        exit 1
        ;;
esac
