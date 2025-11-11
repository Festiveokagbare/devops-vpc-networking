PY=vpcctl.py
SUDO=sudo
FIREWALL=firewall.json
NAT_IFACE=eth0

# VPCs
VPC1_NAME=myvpc
VPC1_CIDR=10.0.0.0/16

VPC2_NAME=vpc2
VPC2_CIDR=10.1.0.0/16

.PHONY: setup create-vpc create-public-subnet create-private-subnet create-vpc2 create-public-subnet2 peer cleanup

create-vpc:
	$(SUDO) ./$(PY) create-vpc $(VPC1_NAME) $(VPC1_CIDR)

create-public-subnet:
	$(SUDO) ./$(PY) create-subnet $(VPC1_NAME) $(VPC1_CIDR) public 10.0.0.0/24 --public --nat_iface $(NAT_IFACE) --firewall_json $(FIREWALL)

create-private-subnet:
	$(SUDO) ./$(PY) create-subnet $(VPC1_NAME) $(VPC1_CIDR) private 10.0.1.0/24 --firewall_json $(FIREWALL)

create-vpc2:
	$(SUDO) ./$(PY) create-vpc $(VPC2_NAME) $(VPC2_CIDR)

create-public-subnet2:
	$(SUDO) ./$(PY) create-subnet $(VPC2_NAME) $(VPC2_CIDR) public 10.1.0.0/24 --public --nat_iface $(NAT_IFACE) --firewall_json $(FIREWALL)

setup: create-vpc create-public-subnet create-private-subnet create-vpc2 create-public-subnet2

peer:
	$(SUDO) ./$(PY) peer-vpc $(VPC1_NAME) $(VPC2_NAME) $(VPC1_CIDR) $(VPC2_CIDR)

cleanup:
	$(SUDO) ./cleanup.sh
