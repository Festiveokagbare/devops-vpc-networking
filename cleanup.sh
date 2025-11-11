#!/bin/bash
echo "🔹 Cleaning up all VPC resources..."

# Delete all network namespaces
for ns in $(ip netns list | awk '{print $1}'); do
    echo "Deleting namespace: $ns"
    ip netns delete "$ns" 2>/dev/null || true
done

# Delete veths and bridges
for v in $(ip link show | awk -F': ' '/@/ {print $2}' | sed 's/@.*//g'); do
    if [ -n "$v" ]; then
        echo "Deleting veth/iface: $v"
        ip link delete "$v" 2>/dev/null || true
    fi
done

for br in $(ip link show type bridge | awk '{print $2}' | sed 's/://g'); do
    echo "Deleting bridge: $br"
    ip link set "$br" down 2>/dev/null || true
    ip link delete "$br" type bridge 2>/dev/null || true
done

iptables -t nat -F 2>/dev/null || true
iptables -F FORWARD 2>/dev/null || true
ebtables -F 2>/dev/null || true
sysctl -w net.ipv4.ip_forward=0 >/dev/null 2>&1 || true

echo "✅ Cleanup completed."
