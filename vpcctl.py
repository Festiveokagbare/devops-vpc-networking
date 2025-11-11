#!/usr/bin/env python3
"""
vpcctl.py - Lightweight VPC primitives on a single Linux host

Design (Option A - AWS-like):
- Bridge IP (gateway) = network_address + 1 (e.g., 10.0.0.1)
- Public subnet namespace gets first usable host IP (network + 2)
  and is configured as the NAT gateway for the VPC (MASQUERADE on host).
- Private subnet namespace default route points to the public namespace IP
  (so private -> public -> internet / peering).
- Peering: host creates veth pair between bridges and adds host routes.
  Namespaces route to remote CIDRs via their local bridge gateway.
- Firewall JSON is applied inside each namespace (iptables INPUT rules).
"""
import argparse
import subprocess
import json
import os
import ipaddress
import shlex

# ---------------- Utilities ----------------
def run(cmd, check=False):
    print(f"Running: {cmd}")
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"Error: {r.stderr.strip()}")
        if check:
            raise Exception(f"Command failed: {cmd}")
    return r

def exists(cmd):
    return subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

def cidr_first_ip(cidr, offset=1):
    net = ipaddress.ip_network(cidr, strict=False)
    # first usable = network + offset (offset 1 -> .1, offset 2 -> .2)
    return str(net.network_address + offset)

# ---------------- Firewall ----------------
def apply_firewall_rules(json_file, ns_name):
    if not os.path.exists(json_file):
        print(f"⚠️ Firewall JSON {json_file} not found, skipping firewall rules for {ns_name}.")
        return

    # flush and apply
    run(f"sudo ip netns exec {ns_name} iptables -F INPUT")
    with open(json_file) as f:
        rules = json.load(f)

    for rule in rules.get("ingress", []):
        port = int(rule["port"])
        proto = rule.get("protocol", "tcp")
        action = rule.get("action", "deny").lower()
        if action == "allow":
            cmd = f"sudo ip netns exec {ns_name} iptables -A INPUT -p {proto} --dport {port} -j ACCEPT"
        else:
            cmd = f"sudo ip netns exec {ns_name} iptables -A INPUT -p {proto} --dport {port} -j DROP"
        run(cmd)

# ---------------- VPC ----------------
def create_vpc(vpc_name, vpc_cidr):
    bridge = f"{vpc_name}-br0"
    gw = cidr_first_ip(vpc_cidr, offset=1)  # .1
    if exists(f"ip link show {bridge}"):
        print(f"Bridge {bridge} already exists, skipping creation.")
    else:
        run(f"sudo ip link add {bridge} type bridge")
        # add bridge address with same prefix length
        prefix = vpc_cidr.split('/')[1]
        run(f"sudo ip addr add {gw}/{prefix} dev {bridge}")
        run(f"sudo ip link set {bridge} up")
        run("sudo sysctl -w net.ipv4.ip_forward=1")
        # Accept forwarding to/from bridge
        run(f"sudo iptables -C FORWARD -i {bridge} -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -i {bridge} -j ACCEPT")
        run(f"sudo iptables -C FORWARD -o {bridge} -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -o {bridge} -j ACCEPT")
    print(f"✅ VPC '{vpc_name}' created with bridge {bridge} (GW: {gw})")

# ---------------- Subnets ----------------
def create_subnet(vpc_name, vpc_cidr, subnet_name, subnet_cidr, is_public=False, nat_iface="eth0", firewall_json=None):
    ns = f"{vpc_name}-{subnet_name}"
    bridge = f"{vpc_name}-br0"

    # compute IP assignment inside the subnet
    # public namespace gets network + 2 (first usable after gateway)
    # private namespace gets network + 3
    net = ipaddress.ip_network(subnet_cidr, strict=False)
    if is_public:
        ns_ip = str(net.network_address + 2)
    else:
        ns_ip = str(net.network_address + 3)

    # host veth name (short but unique)
    veth_host = f"{ns[:10]}-v0"
    veth_ns = f"{ns[:10]}-v1"

    # delete leftover veth on host if present
    if exists(f"ip link show {veth_host}"):
        print(f"Veth {veth_host} already exists, deleting it...")
        run(f"sudo ip link delete {veth_host}")

    # create namespace if not exists
    if not exists(f"ip netns list | grep -w {ns}"):
        run(f"sudo ip netns add {ns}")
    else:
        print(f"Namespace {ns} already exists, skipping creation.")

    # create veth pair (idempotent by deleting prior)
    run(f"sudo ip link add {veth_host} type veth peer name {veth_ns}")
    run(f"sudo ip link set {veth_ns} netns {ns}")
    run(f"sudo ip link set {veth_host} master {bridge}")
    run(f"sudo ip link set {veth_host} up")

    # assign ip inside namespace
    run(f"sudo ip netns exec {ns} ip addr add {ns_ip}/{net.prefixlen} dev {veth_ns}")
    run(f"sudo ip netns exec {ns} ip link set {veth_ns} up")
    run(f"sudo ip netns exec {ns} ip link set lo up")

    # gateway (bridge .1)
    bridge_gw = cidr_first_ip(vpc_cidr, offset=1)

    if is_public:
        # public namespace default route -> bridge gateway
        run(f"sudo ip netns exec {ns} ip route add default via {bridge_gw} dev {veth_ns} 2>/dev/null || true")
        # enable NAT (MASQUERADE) for this subnet (host-level)
        run(f"sudo iptables -t nat -C POSTROUTING -s {subnet_cidr} -o {nat_iface} -j MASQUERADE 2>/dev/null || sudo iptables -t nat -A POSTROUTING -s {subnet_cidr} -o {nat_iface} -j MASQUERADE")
        # ensure host forwarding enabled
        run("sudo sysctl -w net.ipv4.ip_forward=1")
        print(f"✅ Public subnet '{ns}' created with NAT via {nat_iface} (ns IP {ns_ip}, GW {bridge_gw})")
        # When public is created, update all private subnets in same VPC to route via this public ns IP
        update_private_routes_to_public(vpc_name, subnet_name, ns_ip)
    else:
        # private should route to the public namespace IP if exists
        pub_ns = f"{vpc_name}-public"
        pub_ip = None
        # find public ns IP if it exists
        if exists(f"ip netns list | grep -w {pub_ns}"):
            # public ns IP was assigned as network + 2 earlier
            # attempt to find its IP from `ip netns exec <pub_ns> ip -4 addr show`
            out = subprocess.getoutput(f"ip netns exec {pub_ns} ip -4 addr show | awk '/inet /{{print $2}}' | head -n1")
            if out:
                pub_ip = out.split('/')[0]
        if pub_ip:
            # set default route inside private ns to public namespace IP
            run(f"sudo ip netns exec {ns} ip route add default via {pub_ip} dev {veth_ns} 2>/dev/null || sudo ip netns exec {ns} ip route replace default via {pub_ip} dev {veth_ns}")
            print(f"✅ Private subnet '{ns}' created and routed via public namespace {pub_ns} ({pub_ip})")
        else:
            # fallback: route via bridge gateway (will be less "AWS-like" but safe)
            run(f"sudo ip netns exec {ns} ip route add default via {bridge_gw} dev {veth_ns} 2>/dev/null || true")
            print(f"⚠️ Private subnet '{ns}' created but public namespace not found; defaulting route via bridge ({bridge_gw}). Create public subnet to route private via it.")

        # ensure private cannot forward to other subnets directly (isolation via FORWARD rules)
        run(f"sudo iptables -C FORWARD -i {veth_host} -o {bridge} -j DROP 2>/dev/null || sudo iptables -I FORWARD -i {veth_host} -o {bridge} -j DROP")
        run(f"sudo iptables -C FORWARD -i {bridge} -o {veth_host} -j DROP 2>/dev/null || sudo iptables -I FORWARD -i {bridge} -o {veth_host} -j DROP")

    # Apply firewall policy (if any)
    if firewall_json:
        apply_firewall_rules(firewall_json, ns)

# helper: when public created, point existing private subnets to it
def update_private_routes_to_public(vpc_name, pub_subnet_name, pub_ip):
    vpc_prefix = f"{vpc_name}-"
    for ns_line in subprocess.getoutput("ip netns list").splitlines():
        ns = ns_line.strip().split()[0]
        if ns.startswith(vpc_prefix) and ns != f"{vpc_name}-{pub_subnet_name}":
            # assume it's a private or other subnet in this VPC
            # replace default route inside that ns
            print(f"Updating {ns} default route to use public {pub_ip}")
            # find its interface name inside namespace (veth ending with v1)
            out = subprocess.getoutput(f"ip netns exec {ns} ip -o link show | awk -F': ' '{{print $2}}' | grep -E 'v1$' || true")
            if out:
                veth = out.strip()
                run(f"sudo ip netns exec {ns} ip route replace default via {pub_ip} dev {veth} 2>/dev/null || true")

# ---------------- Peering ----------------
def create_peering(vpc1, vpc2, cidr1, cidr2):
    print(f"🔗 Peering {vpc1} <--> {vpc2}")
    br1 = f"{vpc1}-br0"
    br2 = f"{vpc2}-br0"

    # choose veth names: keep them unique, avoid slash/illegal chars
    p0 = f"{vpc1}_{vpc2}_p0"
    p1 = f"{vpc1}_{vpc2}_p1"

    # delete old if present (ignore errors)
    run(f"sudo ip link del {p0}", check=False)
    run(f"sudo ip link del {p1}", check=False)

    # create peer link on host connecting the two bridges
    run(f"sudo ip link add {p0} type veth peer name {p1}")
    run(f"sudo ip link set {p0} master {br1}")
    run(f"sudo ip link set {p1} master {br2}")
    run(f"sudo ip link set {p0} up")
    run(f"sudo ip link set {p1} up")

    # assign link IPs (/30) on host to help with troubleshooting (not required for routing)
    run(f"sudo ip addr add 169.254.100.1/30 dev {p0} 2>/dev/null || true")
    run(f"sudo ip addr add 169.254.100.2/30 dev {p1} 2>/dev/null || true")

    # allow forwarding between the two bridges
    run(f"sudo iptables -C FORWARD -i {br1} -o {br2} -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -i {br1} -o {br2} -j ACCEPT")
    run(f"sudo iptables -C FORWARD -i {br2} -o {br1} -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -i {br2} -o {br1} -j ACCEPT")

    # ensure host routes: route remote VPC CIDR via the peer device
    run(f"sudo ip route add {cidr2} dev {p0} 2>/dev/null || true")
    run(f"sudo ip route add {cidr1} dev {p1} 2>/dev/null || true")

    # enable proxy_arp/forwarding on bridges and peering devices to help with ARP resolution
    run(f"sudo sysctl -w net.ipv4.conf.{br1}.proxy_arp=1 2>/dev/null || true")
    run(f"sudo sysctl -w net.ipv4.conf.{br2}.proxy_arp=1 2>/dev/null || true")
    run(f"sudo sysctl -w net.ipv4.conf.{p0}.proxy_arp=1 2>/dev/null || true")
    run(f"sudo sysctl -w net.ipv4.conf.{p1}.proxy_arp=1 2>/dev/null || true")

    # Add namespace routes: instruct namespaces to route remote CIDR via their local VPC gateway (bridge .1)
    gw1 = cidr_first_ip(cidr1, offset=1)
    gw2 = cidr_first_ip(cidr2, offset=1)
    # for all namespaces in vpc1, add route to cidr2 via gw1
    for ns_line in subprocess.getoutput("ip netns list").splitlines():
        ns = ns_line.strip().split()[0]
        if ns.startswith(f"{vpc1}-"):
            # figure the in-namespace interface name (v1)
            try:
                out = subprocess.getoutput(f"ip netns exec {ns} ip -o link show | awk -F': ' '{{print $2}}' | grep -E 'v1$' || true")
                veth_in_ns = out.strip().splitlines()[0] if out.strip() else None
                if veth_in_ns:
                    run(f"sudo ip netns exec {ns} ip route add {cidr2} via {gw1} dev {veth_in_ns} 2>/dev/null || true")
            except Exception:
                pass
    # for all namespaces in vpc2, add route to cidr1 via gw2
    for ns_line in subprocess.getoutput("ip netns list").splitlines():
        ns = ns_line.strip().split()[0]
        if ns.startswith(f"{vpc2}-"):
            try:
                out = subprocess.getoutput(f"ip netns exec {ns} ip -o link show | awk -F': ' '{{print $2}}' | grep -E 'v1$' || true")
                veth_in_ns = out.strip().splitlines()[0] if out.strip() else None
                if veth_in_ns:
                    run(f"sudo ip netns exec {ns} ip route add {cidr1} via {gw2} dev {veth_in_ns} 2>/dev/null || true")
            except Exception:
                pass

    print(f"✅ Peering created between {vpc1} and {vpc2}. Host routes and namespace routes added.")

# ---------------- Cleanup ----------------
def cleanup():
    print("🔹 Cleaning up all VPC resources...")
    # delete namespaces
    for ns_line in subprocess.getoutput("ip netns list").splitlines():
        ns = ns_line.strip().split()[0]
        if ns:
            print(f"Deleting namespace: {ns}")
            run(f"sudo ip netns delete {ns}", check=False)
    # delete bridges
    for br_line in subprocess.getoutput("ip link show type bridge").splitlines():
        try:
            br = br_line.split(':')[1].strip()
            if br:
                print(f"Deleting bridge: {br}")
                run(f"sudo ip link set {br} down", check=False)
                run(f"sudo ip link delete {br} type bridge", check=False)
        except Exception:
            pass
    # delete peer-like veths
    run("sudo ip link | awk -F': ' '/@/ {print $2}' | xargs -r -I {} sudo ip link del {} 2>/dev/null", check=False)
    # flush iptables
    run("sudo iptables -t nat -F", check=False)
    run("sudo iptables -F FORWARD", check=False)
    run("sudo sysctl -w net.ipv4.ip_forward=0", check=False)
    print("✅ Cleanup completed")

# ---------------- CLI ----------------
def main():
    parser = argparse.ArgumentParser(description="vpcctl CLI - Manage Linux VPCs")
    sp = parser.add_subparsers(dest="cmd")

    p1 = sp.add_parser("create-vpc")
    p1.add_argument("vpc_name")
    p1.add_argument("vpc_cidr")

    p2 = sp.add_parser("create-subnet")
    p2.add_argument("vpc_name")
    p2.add_argument("vpc_cidr")
    p2.add_argument("subnet_name")
    p2.add_argument("subnet_cidr")
    p2.add_argument("--public", action="store_true", help="Make this subnet public (NAT)")
    p2.add_argument("--nat_iface", default="eth0", help="Host interface used for NAT")
    p2.add_argument("--firewall_json", default="firewall.json", help="Firewall policy JSON")

    p3 = sp.add_parser("peer-vpc")
    p3.add_argument("vpc1")
    p3.add_argument("vpc2")
    p3.add_argument("cidr1")
    p3.add_argument("cidr2")

    sp.add_parser("cleanup")

    args = parser.parse_args()
    if args.cmd == "create-vpc":
        create_vpc(args.vpc_name, args.vpc_cidr)
    elif args.cmd == "create-subnet":
        create_subnet(args.vpc_name, args.vpc_cidr, args.subnet_name, args.subnet_cidr,
                      is_public=args.public, nat_iface=args.nat_iface, firewall_json=args.firewall_json)
    elif args.cmd == "peer-vpc":
        create_peering(args.vpc1, args.vpc2, args.cidr1, args.cidr2)
    elif args.cmd == "cleanup":
        cleanup()
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
