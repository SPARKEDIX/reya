# actions/adb_discovery.py
# Zero-dependency mDNS discovery for Android Wireless Debugging.
#
# Phones with Wireless Debugging ON advertise:
#   _adb-tls-connect._tcp.local  → ready to `adb connect` (has current port)
#   _adb-tls-pairing._tcp.local  → pairable with 6-digit code (needs `adb pair`)
#
# scan() returns e.g.:
#   [{"name": "adb-ABC123", "kind": "connect", "host": "Phone.local",
#     "port": 37123, "addresses": ["192.168.1.10"], "txt": {}}]

import socket
import struct
import time

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
CONNECT_SVC = "_adb-tls-connect._tcp.local"
PAIRING_SVC = "_adb-tls-pairing._tcp.local"

_QTYPE_PTR = 12
_QTYPE_SRV = 33
_QTYPE_TXT = 16
_QTYPE_A = 1
_QCLASS_IN_QU = 0x8001  # IN + QU bit → responders unicast-reply to us


def _encode_name(name: str) -> bytes:
    out = b""
    for part in name.rstrip(".").split("."):
        b = part.encode("utf-8")
        out += struct.pack("!B", len(b)) + b
    return out + b"\x00"


def _decode_name(buf: bytes, off: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    end = off
    seen = 0
    while True:
        if off >= len(buf) or seen > 64:
            raise ValueError("bad dns name")
        seen += 1
        length = buf[off]
        if length == 0:
            off += 1
            if not jumped:
                end = off
            break
        if length & 0xC0 == 0xC0:  # compression pointer
            if off + 1 >= len(buf):
                raise ValueError("bad dns pointer")
            ptr = ((length & 0x3F) << 8) | buf[off + 1]
            if not jumped:
                end = off + 2
            off = ptr
            jumped = True
            continue
        off += 1
        labels.append(buf[off:off + length].decode("utf-8", "replace"))
        off += length
        if not jumped:
            end = off
    return ".".join(labels), end


def _build_query(services: list[str]) -> bytes:
    pkt = struct.pack("!HHHHHH", 0, 0x0000, len(services), 0, 0, 0)
    for svc in services:
        pkt += _encode_name(svc) + struct.pack("!HH", _QTYPE_PTR, _QCLASS_IN_QU)
    return pkt


def _parse_packet(buf: bytes) -> list[dict]:
    if len(buf) < 12:
        return []
    _, _, qd, an, ns, ar = struct.unpack("!HHHHHH", buf[:12])
    off = 12
    for _ in range(qd):  # skip questions
        _, off = _decode_name(buf, off)
        off += 4
    recs: list[dict] = []
    for _ in range(an + ns + ar):
        name, off = _decode_name(buf, off)
        if off + 10 > len(buf):
            break
        rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", buf[off:off + 10])
        off += 10
        rdata = buf[off:off + rdlen]
        off += rdlen
        rec: dict = {"name": name, "type": rtype, "ttl": ttl}
        try:
            if rtype == _QTYPE_PTR:
                rec["ptr"], _ = _decode_name(buf, off - rdlen)
            elif rtype == _QTYPE_SRV and rdlen >= 6:
                prio, weight, port = struct.unpack("!HHH", rdata[:6])
                target, _ = _decode_name(buf, off - rdlen + 6)
                rec.update({"port": port, "target": target,
                            "priority": prio, "weight": weight})
            elif rtype == _QTYPE_TXT:
                txt: dict = {}
                i = 0
                while i < len(rdata):
                    ln = rdata[i]
                    i += 1
                    kv = rdata[i:i + ln].decode("utf-8", "replace")
                    i += ln
                    if "=" in kv:
                        k, v = kv.split("=", 1)
                        txt[k] = v
                    elif kv:
                        txt[kv] = ""
                rec["txt"] = txt
            elif rtype == _QTYPE_A and rdlen == 4:
                rec["address"] = socket.inet_ntoa(rdata)
        except Exception:
            continue
        recs.append(rec)
    return recs


def _short(instance: str, service: str) -> str:
    suffix = "." + service
    if instance.endswith(suffix):
        return instance[: -len(suffix)]
    return instance


def _collect(timeout: float) -> list[dict]:
    query = _build_query([CONNECT_SVC, PAIRING_SVC])
    recs: list[dict] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", 0))
        except OSError:
            pass
        try:  # also hear multicast replies, not just unicast
            mreq = struct.pack(
                "!4s4s",
                socket.inet_aton(MDNS_ADDR),
                socket.inet_aton("0.0.0.0"),
            )
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError:
            pass
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        except OSError:
            pass
        sock.settimeout(max(0.5, timeout))
        deadline = time.time() + timeout
        try:
            sock.sendto(query, (MDNS_ADDR, MDNS_PORT))
        except OSError:
            return []
        while time.time() < deadline:
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            except OSError:
                break
            try:
                recs.extend(_parse_packet(data))
            except Exception:
                continue
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return recs


def scan(timeout: float = 4.0) -> list[dict]:
    """Discover wireless-debugging Android devices on the LAN."""
    recs = _collect(timeout)

    ptrs: dict[str, list[str]] = {}   # service -> instances
    srvs: dict[str, dict] = {}        # instance(lower) -> srv
    txts: dict[str, dict] = {}        # instance(lower) -> txt
    addrs: dict[str, list[str]] = {}  # host(lower, no dot) -> ips

    for r in recs:
        t = r.get("type")
        if t == _QTYPE_PTR and r.get("ptr"):
            ptrs.setdefault(r["name"].rstrip(".").lower(), []).append(r["ptr"])
        elif t == _QTYPE_SRV and r.get("target"):
            srvs[r["name"].rstrip(".").lower()] = r
        elif t == _QTYPE_TXT:
            txts[r["name"].rstrip(".").lower()] = r.get("txt", {})
        elif t == _QTYPE_A and r.get("address"):
            addrs.setdefault(r["name"].rstrip(".").lower(), []).append(r["address"])

    # Second quick round for SRV targets missing A records
    missing = [s["target"] for s in srvs.values()
               if s["target"].rstrip(".").lower() not in addrs]
    if missing:
        try:
            pkt = struct.pack("!HHHHHH", 0, 0x0000, len(missing), 0, 0, 0)
            for host in missing:
                pkt += _encode_name(host) + struct.pack("!HH", _QTYPE_A, _QCLASS_IN_QU)
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("", 0))
                sock.settimeout(1.2)
                sock.sendto(pkt, (MDNS_ADDR, MDNS_PORT))
                end = time.time() + 1.2
                while time.time() < end:
                    try:
                        data, _ = sock.recvfrom(4096)
                    except (socket.timeout, OSError):
                        break
                    try:
                        for r in _parse_packet(data):
                            if r.get("type") == _QTYPE_A and r.get("address"):
                                addrs.setdefault(
                                    r["name"].rstrip(".").lower(), []).append(r["address"])
                    except Exception:
                        continue
            finally:
                try:
                    sock.close()
                except Exception:
                    pass
        except Exception:
            pass

    devices: list[dict] = []
    seen: set[tuple] = set()
    for svc in (CONNECT_SVC, PAIRING_SVC):
        kind = "connect" if svc == CONNECT_SVC else "pairing"
        for inst in ptrs.get(svc.lower(), []):
            srv = srvs.get(inst.rstrip(".").lower(), {})
            port = srv.get("port")
            host = srv.get("target", "")
            ips = list(dict.fromkeys(
                addrs.get(host.rstrip(".").lower(), []))) if host else []
            key = (kind, (ips[0] if ips else ""), port or 0, inst.lower())
            if key in seen:
                continue
            seen.add(key)
            devices.append({
                "name": _short(inst, svc),
                "kind": kind,
                "host": host,
                "port": port,
                "addresses": ips,
                "txt": txts.get(inst.rstrip(".").lower(), {}),
            })
    return devices


def format_devices(devices: list[dict]) -> str:
    if not devices:
        return ("No wireless-debugging phones found on this WiFi, sir. "
                "On the phone: Developer options -> Wireless debugging ON, "
                "then Scan again — or connect manually with IP.")
    lines = [f"Found {len(devices)} device(s) on this WiFi:"]
    for d in devices:
        addr = (d["addresses"][0] + f":{d['port']}"
                if d["addresses"] and d["port"] else (d["host"] or d["name"]))
        if d["kind"] == "pairing":
            lines.append(f"- {d['name']} — pairable at {addr} (needs 6-digit code, use pair).")
        else:
            lines.append(f"- {d['name']} — connect {addr} (one tap, no typing).")
    return "\n".join(lines)


def _selftest_parser() -> str:
    """Builds a synthetic mDNS response (with compression pointer) and parses it."""
    inst = "adb-ABC123._adb-tls-connect._tcp.local"
    target = "Pixel-8.local"
    pkt = struct.pack("!HHHHHH", 0, 0x8400, 0, 3, 0, 0)
    # Answer 1: PTR CONNECT_SVC -> instance
    pkt += _encode_name(CONNECT_SVC) + struct.pack("!HHIH", 12, 1, 120, len(_encode_name(inst)))
    pkt += _encode_name(inst)
    # Answer 2: SRV instance -> port 37123, target (target encoded inline)
    srv_rdata = struct.pack("!HHH", 0, 0, 37123) + _encode_name(target)
    pkt += _encode_name(inst) + struct.pack("!HHIH", 33, 1, 120, len(srv_rdata)) + srv_rdata
    # Answer 3: A target -> 192.168.1.10, name via compression pointer to answer 2's target.
    # Find offset of target encoding: recompute by locating it.
    t_enc = _encode_name(target)
    t_off = pkt.find(t_enc)
    assert t_off > 0, "test setup failed"
    ptr = struct.pack("!BB", 0xC0 | (t_off >> 8), t_off & 0xFF)
    pkt += ptr + struct.pack("!HHIH", 1, 1, 120, 4) + socket.inet_aton("192.168.1.10")

    recs = _parse_packet(pkt)
    assert len(recs) == 3, f"expected 3 records, got {len(recs)}: {recs}"
    assert recs[0].get("ptr") == inst, recs[0]
    assert recs[1].get("port") == 37123 and recs[1].get("target") == target, recs[1]
    assert recs[2].get("address") == "192.168.1.10", recs[2]
    return "parser self-test PASS (3 records, pointer OK)"


if __name__ == "__main__":
    print(_selftest_parser())
    print("Scanning LAN for 3s...")
    found = scan(timeout=3.0)
    print(format_devices(found))
