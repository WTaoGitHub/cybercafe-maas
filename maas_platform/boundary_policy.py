"""Pre-DNAT boot fence after conntrack, including replies to local outbound flows."""
import ipaddress
from .container_ingress import container_http_clients

CHAIN='MAAS-P4-EARLY'
TABLE='mangle'
REPLY_MATCH='-m conntrack --ctstate ESTABLISHED --ctdir REPLY'
PORTS='8820,10150:10151,10161,11435,18080,18830:18835,40000:40063,41000:41999'


def native_sources(config):
    """Explicit IPv4 networks for the controller's published native API only."""
    values=config.get('native_server_cidrs',[])
    if not isinstance(values,list):raise ValueError('native_server_cidrs must be a list')
    if values and config.get('node')!='XZ-31-001':raise ValueError('Native API exception requires controller')
    result=[]
    for value in values:
        network=ipaddress.IPv4Network(value)
        if network.prefixlen==0:raise ValueError('Default route is not a worker network')
        result.append(str(network))
    return sorted(set(result))


def rules(config,family,trusted_bridge=()):
    clients=container_http_clients(config)
    out=[f'-A {CHAIN} -i lo -j RETURN', f'-A {CHAIN} {REPLY_MATCH} -j RETURN']
    if family==4:
        for row in clients:
            out.append(f'-A {CHAIN} -i {row["interface"]} -s {row["source_cidr"]} -d {row["listen_address"]}/32 -p tcp --dport 18831 -j RETURN')
        if config['interface'] is not None:
            for cidr in native_sources(config):
                out.append(f'-A {CHAIN} -i {config["interface"]} -s {cidr} -d 10.11.31.1/32 -p tcp --dport 18080 -j RETURN')
            for address in ('10.11.31.1','10.11.31.2'):out.append(f'-A {CHAIN} -i {config["interface"]} -s {address}/32 -j RETURN')
        for address in trusted_bridge:out.append(f'-A {CHAIN} -i docker0 -s {address}/32 -j RETURN')
    out.append(f'-A {CHAIN} -m addrtype --dst-type LOCAL -p tcp -m multiport --dports {PORTS} -j DROP')
    if family==4:
        for cidr in config['bridge_subnets']:out.append(f'-A {CHAIN} -d {cidr} -p tcp -m multiport --dports 80,8820,11435,40000:40063 -j DROP')
    return out
