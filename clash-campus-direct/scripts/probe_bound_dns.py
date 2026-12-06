"""Query an IPv4 DNS server from a specific Windows interface."""

import argparse
import ipaddress
import json
import secrets
import socket
import struct
import sys

IP_UNICAST_IF = 31
A, CNAME, AAAA = 1, 5, 28


def read_name(packet, offset):
    """Read a DNS name, following compression pointers within the packet."""
    labels = []
    after_name = None
    visited = set()
    while True:
        if offset >= len(packet) or offset in visited:
            raise ValueError("Invalid compressed DNS name")
        visited.add(offset)
        size = packet[offset]
        if size == 0:
            return ".".join(labels), after_name or offset + 1
        if size & 0xC0 == 0xC0:
            pointer = struct.unpack_from("!H", packet, offset)[0]
            if after_name is None:
                after_name = offset + 2
            offset = pointer & 0x3FFF
            continue
        offset += 1
        if size > 63 or offset + size > len(packet):
            raise ValueError("Invalid DNS label")
        labels.append(packet[offset:offset + size].decode("ascii"))
        offset += size


def read_answers(packet, txid, name, record_type):
    identifier, flags, questions, answers, _, _ = struct.unpack_from("!6H", packet)
    if identifier != txid or not flags & 0x8000 or questions != 1:
        raise ValueError("DNS response does not match the query")
    if flags & 0x0200:
        raise ValueError("DNS UDP response was truncated")
    qname, offset = read_name(packet, 12)
    qtype, qclass = struct.unpack_from("!HH", packet, offset)
    if qname.lower() != name.lower() or (qtype, qclass) != (record_type, 1):
        raise ValueError("DNS response question does not match the query")
    if flags & 0xF:
        raise ValueError(f"DNS server returned response code {flags & 0xF}")

    offset += 4
    records = []
    for _ in range(answers):
        owner, offset = read_name(packet, offset)
        kind, record_class, ttl, size = struct.unpack_from("!HHIH", packet, offset)
        start = offset + 10
        offset = start + size
        if offset > len(packet):
            raise ValueError("Incomplete DNS answer")
        if record_class != 1:
            continue
        if kind == A:
            value = str(ipaddress.IPv4Address(packet[start:offset]))
        elif kind == AAAA:
            value = str(ipaddress.IPv6Address(packet[start:offset]))
        elif kind == CNAME:
            value, end = read_name(packet, start)
            if end != offset:
                raise ValueError("Invalid CNAME answer")
        else:
            continue
        records.append({"name": owner, "type": {A: "A", AAAA: "AAAA", CNAME: "CNAME"}[kind],
                        "value": value, "ttl": ttl})
    return records


def query(args):
    name = args.domain.rstrip(".").encode("idna").decode("ascii")
    labels = [label.encode("ascii") for label in name.split(".")]
    if any(not label or len(label) > 63 for label in labels) or len(name) > 253:
        raise ValueError("Expected a DNS hostname")
    record_type = {"A": A, "AAAA": AAAA}[args.query_type]
    txid = secrets.randbits(16)
    wire_name = b"".join(bytes([len(label)]) + label for label in labels) + b"\0"
    request = struct.pack("!6H", txid, 0x0100, 1, 0, 0, 0) + wire_name
    request += struct.pack("!HH", record_type, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(4)
        sock.setsockopt(socket.IPPROTO_IP, IP_UNICAST_IF, struct.pack("!I", args.interface_index))
        sock.bind((str(args.source), 0))
        sock.connect((str(args.server), 53))
        sock.send(request)
        packet = sock.recv(65535)
    return read_answers(packet, txid, name, record_type)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", help="DNS hostname")
    parser.add_argument("--server", required=True, type=ipaddress.IPv4Address)
    parser.add_argument("--interface-index", required=True, type=int)
    parser.add_argument("--source", required=True, type=ipaddress.IPv4Address)
    parser.add_argument("--type", choices=["A", "AAAA"], default="A", dest="query_type")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This probe uses the Windows IP_UNICAST_IF socket option")
    if not 0 < args.interface_index < 2**32:
        parser.error("Expected a positive Windows interface index")
    try:
        answers = query(args)
    except (OSError, ValueError, struct.error) as exc:
        parser.exit(1, f"DNS probe failed: {exc}\n")
    print(json.dumps({"server": str(args.server), "source": str(args.source), "answers": answers}, indent=2))


if __name__ == "__main__":
    main()
