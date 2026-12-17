"""Bind the MaaS business edge to its fixed private consumer address."""
import ipaddress
import re


def render_private_consumer_nginx(base, address):
    address = ipaddress.IPv4Address(address)
    if not any(address in ipaddress.IPv4Network(cidr) for cidr in
               ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        raise ValueError('Consumer service requires a private IPv4 address')
    if base.count('    server {') != 1:
        raise ValueError('Expected canonical single-server HTTP template')
    ipv4 = 'listen 127.0.0.1:18831;'
    ipv6 = '        listen [::1]:18831;\n'
    if ipv4 not in base or ipv6 not in base or len(re.findall(r'\blisten\s', base)) != 2:
        raise ValueError('Expected loopback HTTP template')
    return base.replace(ipv4, f'listen {address}:18831;').replace(ipv6, '')
