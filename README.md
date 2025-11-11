# devops-vpc-networking

## Virtual Private Cloud (VPC) on Linux – from First Principles

This project implements a **mini Virtual Private Cloud (VPC)** using native Linux networking primitives:

* Network Namespaces
* Veth Pairs
* Linux Bridge (acting as VPC router)
* Static Routing
* iptables NAT & firewall rules

The goal is to simulate how AWS/GCP/Azure VPCs work *under the hood*.

---

## ✅ Features Implemented

* Create VPCs with custom CIDR ranges
* Add subnets (public + private) under each VPC
* Public subnet gets NAT access to the internet
* Private subnet has internal-only networking
* Subnet routing through a Linux bridge (VPC router)
* VPC Isolation (multiple VPCs cannot communicate)
* Optional VPC Peering via static routes
* Security group–like firewall rules using `iptables`
* Full cleanup and resource teardown

---

## 🧰 CLI Usage – vpcctl

### Create VPC

```sh
./vpcctl create --vpc myvpc --cidr 10.0.0.0/16
```

### Add Subnets

```sh
./vpcctl add-subnet --vpc myvpc --subnet public --cidr 10.0.1.0/24
./vpcctl add-subnet --vpc myvpc --subnet private --cidr 10.0.2.0/24
```

### Deploy Application Inside Namespace

```sh
./vpcctl deploy --vpc myvpc --subnet public
```

This runs a lightweight web server (Python HTTP or Nginx).

### Test Connectivity

```sh
sudo ip netns exec myvpc-public ping 10.0.2.5
```

### Enable VPC Peering

```sh
./vpcctl peer --vpc1 myvpc --vpc2 prodvpc
```

### Delete VPC

```sh
./vpcctl delete --vpc myvpc
```

This removes everything: namespaces, veth pairs, bridge, firewall rules.

---

## 📂 Project Structure

```
├── vpcctl              # Main CLI
├── cleanup.sh          # Deletes all created resources
├── Makefile            # Quick entry commands
├── diagrams/           # Architecture diagrams
└── README.md
```

---

## 📡 Architecture Overview

```
        LINUX HOST
          │
       ┌──┴──────────────┐
       │   VPC Bridge    │  (acts as router)
       └──┬──────────────┘
          │
 ┌────────┴─────────┐
 │                  │
PUBLIC SUBNET   PRIVATE SUBNET
 (namespace)      (namespace)
   │                 │
   ▼                 ▼
 NAT → Internet    Internal only
```

---

## 🧪 Acceptance Tests

| Test                           | Expected Result              |
| ------------------------------ | ---------------------------- |
| Subnet to subnet communication | ✅ Works                      |
| Public subnet outbound access  | ✅ NAT through host interface |
| Private subnet outbound access | ❌ Blocked                    |
| VPC-to-VPC communication       | ❌ Blocked by default         |
| After peering                  | ✅ Allowed                    |

---

## Author

**Festus Okagbare**

---

## License

MIT License
