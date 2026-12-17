"""Dedicated mTLS gatekeeper for bci-control-signal to peripheral connections."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
import tempfile
import time

import datetime as dt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID as EKU, NameOID
from PIL import Image

DEFAULT_SERVER_NAME = "paired-arm.local"


def connection_detail(stage, host, port, exc, server_name=None):
    if isinstance(exc, ssl.SSLCertVerificationError):
        hint = '检查受信任 CA、有效期和服务名与证书 SAN 是否匹配'
    elif isinstance(exc, ssl.SSLError):
        hint = '检查两端 TLS 模式、客户端证书及双方信任的 CA'
    elif isinstance(exc, socket.gaierror):
        hint = '主机名解析失败，请核对主机名或填写 IP 地址'
    elif isinstance(exc, ConnectionRefusedError):
        hint = '连接被拒绝，请确认对端正在此地址和端口监听'
    elif isinstance(exc, TimeoutError):
        hint = '连接超时，请检查网络、防火墙和对端服务状态'
    else:
        hint = '请检查网络和对端服务状态'
    dns = f'（TLS 服务名：{server_name}）' if server_name else ''
    return f'{stage} {host}:{port}{dns}：{hint}。原始错误：{str(exc) or type(exc).__name__}'


def load_identity(ctx, ca, cert, key, password, role):
    check_tls_files(ca, cert, key, role)
    try:
        ctx.load_verify_locations(cafile=str(ca))
    except OSError as exc:
        raise OSError(f'无法加载 CA 证书 {Path(ca).absolute()}：请检查读取权限和 PEM 格式。{exc}') from exc
    try:
        ctx.load_cert_chain(cert, key, password=lambda: password or '')
    except OSError as exc:
        raise OSError(f'无法加载{role}证书 {Path(cert).absolute()} 和私钥 {Path(key).absolute()}：'
                      f'请检查读取权限、PEM 格式、密钥配对和私钥口令。{exc}') from exc


def check_tls_files(ca, cert, key, role):
    missing = [f'{kind}：{Path(path).absolute()}' for kind, path in
               [('CA 证书', ca), (f'{role}证书', cert), (f'{role}私钥', key)]
               if not Path(path).is_file()]
    if missing:
        raise FileNotFoundError('缺少 TLS 身份文件（需要普通文件）：\n' + '\n'.join(missing))


def read_certificate(path: str | Path) -> bytes:
    """Read a single PEM client certificate from a .crt/.pem file or QR image."""
    cert_path = Path(path)
    if cert_path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
        import zxingcpp

        with Image.open(cert_path) as image:
            codes = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        if len(codes) != 1:
            raise ValueError("Expected one certificate QR code")
        pem = codes[0].bytes
    else:
        pem = cert_path.read_bytes()
    if (
        not pem.startswith(b"-----BEGIN CERTIFICATE-----")
        or pem.count(b"-----END CERTIFICATE-----") != 1
        or not pem.rstrip().endswith(b"-----END CERTIFICATE-----")
    ):
        raise ValueError("Expected a single PEM certificate")
    x509.load_pem_x509_certificate(pem)
    return pem


@dataclass(frozen=True)
class PeripheralMTLSConfig:
    """Connection and identity parameters for a peripheral mTLS channel."""

    host: str
    port: int
    ca_path: Path
    cert_path: Path
    key_path: Path
    password: str = ""
    server_name: str = DEFAULT_SERVER_NAME


def build_client_context(
    ca_path: str | Path,
    cert_path: str | Path,
    key_path: str | Path,
    password: str = "",
) -> ssl.SSLContext:
    """Build a TLS 1.3 mutual-TLS client context from CA, cert/QR, and private key."""
    check_tls_files(ca_path, cert_path, key_path, '客户端')
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(cafile=str(ca_path))
    with tempfile.TemporaryDirectory() as directory:
        cert = Path(directory) / "client.crt"
        cert.write_bytes(read_certificate(cert_path))
        ctx.load_cert_chain(cert, str(key_path), password=lambda: password or "")
    return ctx


class PeripheralMTLSGate:
    """Reusable mTLS gatekeeper shared by all signal-to-peripheral controllers."""

    def __init__(self, config: PeripheralMTLSConfig):
        self.config = config
        self.context = build_client_context(
            config.ca_path,
            config.cert_path,
            config.key_path,
            config.password,
        )

    def connect(self, timeout: float = 3.0, *, nodelay: bool = False) -> ssl.SSLSocket:
        raw = socket.create_connection((self.config.host, self.config.port), timeout=timeout)
        try:
            if nodelay:
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return self.context.wrap_socket(raw, server_hostname=self.config.server_name)
        except BaseException:
            raw.close()
            raise

def probe_peripheral_mtls(config: PeripheralMTLSConfig, timeout: float = 0.25) -> tuple[bool, str | ConnectionRefusedError]:
    """Try a quick mTLS handshake against a peripheral endpoint and close immediately."""
    try:
        sock = PeripheralMTLSGate(config).connect(timeout=timeout)
    except ConnectionRefusedError as exc:
        return False, exc
    except Exception as exc:
        return False, connection_detail('检测下游', config.host, config.port, exc, config.server_name)
    try:
        sock.close()
    except OSError:
        pass
    return True, ""


def default_local_pairing_dir() -> Path:
    """Return the user-writable directory for local loopback mTLS auto-pairing."""
    return Path.home() / ".bci-control" / "local-mtls"


def ensure_local_pairing(
    directory: Path | None = None,
    *,
    force: bool = False,
) -> dict[str, Path]:
    """Ensure a valid local loopback mTLS CA, server, and client bundle exists."""
    base = Path(directory) if directory is not None else default_local_pairing_dir()
    bundle = {
        "dir": base,
        "ca_path": base / "ca.crt",
        "ca_key_path": base / "ca.key",
        "cert_path": base / "client.crt",
        "key_path": base / "client.key",
        "server_cert_path": base / "server.crt",
        "server_key_path": base / "server.key",
    }
    required = ("ca_path", "cert_path", "key_path", "server_cert_path", "server_key_path")
    if not force and all(bundle[k].is_file() for k in required):
        return bundle

    base.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    not_before = now - dt.timedelta(minutes=5)
    not_after = now + dt.timedelta(days=3650)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BCI-Control Local CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    server_key = ec.generate_private_key(ec.SECP256R1())
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, DEFAULT_SERVER_NAME)]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(DEFAULT_SERVER_NAME),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([EKU.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    client_key = ec.generate_private_key(ec.SECP256R1())
    client_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bci-local-client")]))
        .issuer_name(ca_name)
        .public_key(client_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([EKU.CLIENT_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    no_enc = ser.NoEncryption()
    bundle["ca_path"].write_bytes(ca_cert.public_bytes(ser.Encoding.PEM))
    bundle["ca_key_path"].write_bytes(ca_key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, no_enc))
    bundle["server_cert_path"].write_bytes(server_cert.public_bytes(ser.Encoding.PEM))
    bundle["server_key_path"].write_bytes(server_key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, no_enc))
    bundle["cert_path"].write_bytes(client_cert.public_bytes(ser.Encoding.PEM))
    bundle["key_path"].write_bytes(client_key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, no_enc))
    return bundle


def build_local_mtls_config(
    host: str = "127.0.0.1",
    port: int = 18765,
    *,
    directory: Path | None = None,
) -> PeripheralMTLSConfig:
    """Build a PeripheralMTLSConfig backed by the local loopback auto-pairing bundle."""
    bundle = ensure_local_pairing(directory)
    return PeripheralMTLSConfig(
        host=host,
        port=port,
        ca_path=bundle["ca_path"],
        cert_path=bundle["cert_path"],
        key_path=bundle["key_path"],
        password="",
        server_name=DEFAULT_SERVER_NAME,
    )


def default_upstream_identity_dir() -> Path:
    """Return the OS-specific user-writable data directory for upstream mTLS identity files."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "BCI-Control" / "upstream-mtls"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BCI-Control" / "upstream-mtls"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "bci-control" / "upstream-mtls"



def default_upstream_device_name() -> str:
    """Return a valid DNS label derived from the local hostname for upstream CSRs."""
    import re
    import socket

    raw = (socket.gethostname() or "sm-bridge").split(".", 1)[0]
    cleaned = re.sub(r"[^a-zA-Z0-9-]", "-", raw).strip("-")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"sm-{cleaned}" if cleaned else "sm-bridge"
    cleaned = cleaned[:63].rstrip("-")
    return cleaned or "sm-bridge"


def generate_upstream_request(
    directory: Path | None = None,
    *,
    name: str | None = None,
    password: bytes | None = None,
    overwrite: bool = False,
    server: bool = False,
) -> tuple[Path, Path]:
    """Generate smbridge.key and smbridge.csr in the upstream mTLS identity directory."""
    import re
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    target = Path(directory) if directory is not None else (manual_identity_dir() if server else default_upstream_identity_dir())
    device_name = (name or default_upstream_device_name()).strip()
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,61}[a-zA-Z0-9]|[a-zA-Z]", device_name):
        raise ValueError("Choose a DNS label such as arm-01 or exo-01")

    stem = 'terminal' if server else 'smbridge'
    key_path = target / f'{stem}.key'
    csr_path = target / f'{stem}.csr'
    if not overwrite and (key_path.exists() or csr_path.exists()):
        raise FileExistsError(f"Identity files already exist in {target}")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_name)])
    builder = x509.CertificateSigningRequestBuilder().subject_name(subject)
    if server:
        from cryptography.x509.oid import ExtendedKeyUsageOID
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(device_name)]), critical=False)
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    csr = builder.sign(key, hashes.SHA256())
    encryption = (
        serialization.BestAvailableEncryption(password)
        if password
        else serialization.NoEncryption()
    )
    key_bytes = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        encryption,
    )
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if overwrite else os.O_EXCL)
    with os.fdopen(os.open(key_path, flags, 0o600), 'wb') as handle:
        handle.write(key_bytes)
    if os.name == "posix":
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    csr_path.write_bytes(csr.public_bytes(serialization.Encoding.PEM))
    return key_path, csr_path


def manual_identity_dir() -> Path:
    return default_upstream_identity_dir().with_name('manual-source-mtls')


def resolve_upstream_identity_files(directory: Path | None = None) -> tuple[Path, Path, Path]:
    """Return (ca_path, cert_path, key_path), preferring smbridge.* with terminal.* fallback."""
    target = Path(directory) if directory is not None else default_upstream_identity_dir()
    ca_path = target / "rootCA.crt"
    if (target / "smbridge.key").is_file() or (target / "smbridge.crt").is_file():
        return ca_path, target / "smbridge.crt", target / "smbridge.key"
    if (target / "terminal.key").is_file() or (target / "terminal.crt").is_file():
        return ca_path, target / "terminal.crt", target / "terminal.key"
    return ca_path, target / "smbridge.crt", target / "smbridge.key"


def upstream_identity_status(directory: Path | None = None) -> tuple[str, Path]:
    """Return ('ready' | 'pending' | 'missing', directory) for the upstream mTLS folder."""
    target = Path(directory) if directory is not None else default_upstream_identity_dir()
    ca_path, cert_path, key_path = resolve_upstream_identity_files(target)
    has_key = key_path.is_file()
    has_csr = (target / "smbridge.csr").is_file() or (target / "terminal.csr").is_file()
    has_cert = cert_path.is_file()
    has_ca = ca_path.is_file()
    if has_key and has_cert and has_ca:
        return "ready", target
    if has_key and has_csr:
        return "pending", target
    return "missing", target

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
NEURALINSIGHT_MDNS_SERVICE = "_neuralinsight._tcp.local."


@dataclass(frozen=True)
class DiscoveredUpstreamHost:
    """An upstream DataHub TLS endpoint discovered via mDNS or local probing."""

    host: str
    port: int
    server_name: str = ""
    service_name: str = ""
    via_mdns: bool = False


def _encode_dns_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    next_offset = offset
    seen: set[int] = set()
    while offset < len(packet):
        if offset in seen:
            break
        seen.add(offset)
        length = packet[offset]
        if length == 0:
            offset += 1
            if not jumped:
                next_offset = offset
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= len(packet):
                break
            pointer = ((length & 0x3F) << 8) | packet[offset + 1]
            if not jumped:
                next_offset = offset + 2
            offset = pointer
            jumped = True
            continue
        offset += 1
        labels.append(packet[offset : offset + length].decode("utf-8", errors="ignore"))
        offset += length
        if not jumped:
            next_offset = offset
    return ".".join(labels), next_offset


def _build_mdns_ptr_query(service: str = NEURALINSIGHT_MDNS_SERVICE) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
    question = _encode_dns_name(service) + struct.pack("!HH", 12, 0x8001)
    return header + question


def _parse_mdns_packet(packet: bytes) -> dict[str, dict]:
    """Extract PTR, SRV, TXT, and A records from a raw DNS/mDNS packet."""
    out: dict[str, dict] = {"ptr": {}, "srv": {}, "txt": {}, "a": {}}
    if len(packet) < 12:
        return out
    _, _, qdcount, ancount, nscount, arcount = struct.unpack("!HHHHHH", packet[:12])
    offset = 12
    for _ in range(qdcount):
        _, offset = _decode_dns_name(packet, offset)
        offset += 4
    total_rr = ancount + nscount + arcount
    for _ in range(total_rr):
        if offset >= len(packet):
            break
        name, offset = _decode_dns_name(packet, offset)
        if offset + 10 > len(packet):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        offset += 10
        rdata_start = offset
        rdata_end = offset + rdlength
        if rdata_end > len(packet):
            break
        lname = name.lower().rstrip(".")
        if rtype == 12:  # PTR
            target, _ = _decode_dns_name(packet, rdata_start)
            out["ptr"].setdefault(lname, set()).add(target.lower().rstrip("."))
        elif rtype == 33 and rdlength >= 6:  # SRV
            _prio, _weight, port = struct.unpack("!HHH", packet[rdata_start : rdata_start + 6])
            target, _ = _decode_dns_name(packet, rdata_start + 6)
            out["srv"][lname] = (target.lower().rstrip("."), port)
        elif rtype == 16:  # TXT
            pos = rdata_start
            kv: dict[str, str] = {}
            while pos < rdata_end:
                slen = packet[pos]
                pos += 1
                raw_item = packet[pos : pos + slen].decode("utf-8", errors="ignore")
                pos += slen
                if "=" in raw_item:
                    k, v = raw_item.split("=", 1)
                    kv[k.strip()] = v.strip()
            out["txt"].setdefault(lname, {}).update(kv)
        elif rtype == 1 and rdlength == 4:  # A
            ip = socket.inet_ntoa(packet[rdata_start:rdata_end])
            out["a"][lname] = ip
        offset = rdata_end
    return out


def discover_neuralinsight_mdns(
    *,
    role: str = "robotarm",
    default_port: int = 15215,
    timeout: float = 0.4,
) -> list[DiscoveredUpstreamHost]:
    """Browse ``_neuralinsight._tcp.local.`` via UDP multicast mDNS."""
    txt_port_key = "port4exosk" if role == "exoskeleton" else "port4rbarm"
    service_key = NEURALINSIGHT_MDNS_SERVICE.lower().rstrip(".")
    records: dict[str, dict] = {"ptr": {}, "srv": {}, "txt": {}, "a": {}}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(0.08)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        except OSError:
            pass
        try:
            sock.sendto(_build_mdns_ptr_query(), (MDNS_ADDR, MDNS_PORT))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    data, _addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                parsed = _parse_mdns_packet(data)
                for k, vals in parsed["ptr"].items():
                    records["ptr"].setdefault(k, set()).update(vals)
                records["srv"].update(parsed["srv"])
                for k, kv in parsed["txt"].items():
                    records["txt"].setdefault(k, {}).update(kv)
                records["a"].update(parsed["a"])
        finally:
            sock.close()
    except OSError:
        return []

    instances = set(records["ptr"].get(service_key, ()))
    for inst in records["srv"]:
        if inst.endswith("." + service_key):
            instances.add(inst)
    for inst in records["txt"]:
        if inst.endswith("." + service_key):
            instances.add(inst)

    discovered: list[DiscoveredUpstreamHost] = []
    for inst in sorted(instances):
        srv = records["srv"].get(inst)
        target = srv[0] if srv else ""
        ip = records["a"].get(target, "")
        if not ip:
            continue
        txt = records["txt"].get(inst, {})
        port_val = default_port
        if txt_port_key in txt:
            try:
                parsed_port = int(txt[txt_port_key])
                if 1 <= parsed_port <= 65535:
                    port_val = parsed_port
            except ValueError:
                pass
        elif srv and 1 <= srv[1] <= 65535:
            port_val = srv[1]
        short_name = inst.split("." + service_key, 1)[0]
        discovered.append(
            DiscoveredUpstreamHost(
                host=ip,
                port=port_val,
                server_name="",
                service_name=short_name,
                via_mdns=True,
            )
        )
    return discovered


def _candidate_hosts() -> list[str]:
    hosts: list[str] = ["127.0.0.1"]
    try:
        local_name = socket.gethostname()
        for info in socket.getaddrinfo(local_name, None, family=socket.AF_INET):
            ip = info[4][0]
            if ip and ip not in hosts:
                hosts.append(ip)
    except OSError:
        pass
    arp_file = Path("/proc/net/arp")
    if arp_file.is_file():
        try:
            for line in arp_file.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 4 and parts[2] != "0x0" and parts[0] not in hosts:
                    hosts.append(parts[0])
        except OSError:
            pass
    return hosts[:32]


def _probe_tls_host(host: str, port: int, timeout: float) -> tuple[str, str] | None:
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with ctx.wrap_socket(raw, server_hostname=host) as tls_sock:
                der = tls_sock.getpeercert(binary_form=True)
                dns_name = ""
                if der:
                    cert = x509.load_der_x509_certificate(der)
                    try:
                        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
                        dns_names = san.value.get_values_for_type(x509.DNSName)
                        if dns_names:
                            dns_name = dns_names[0]
                    except x509.ExtensionNotFound:
                        pass
                return host, dns_name
    except OSError:
        return None


def discover_upstream_tls_hosts(
    port: int = 15215,
    timeout: float = 0.25,
    *,
    role: str = "robotarm",
) -> list[DiscoveredUpstreamHost]:
    """Discover upstream DataHub TLS hosts via mDNS (``_neuralinsight._tcp.local.``) and local probing."""
    mdns_hosts = discover_neuralinsight_mdns(role=role, default_port=port, timeout=max(timeout, 0.35))
    seen: dict[tuple[str, int], DiscoveredUpstreamHost] = {}

    probe_targets: list[tuple[str, int, DiscoveredUpstreamHost | None]] = []
    for item in mdns_hosts:
        key = (item.host, item.port)
        if key not in seen:
            seen[key] = item
            probe_targets.append((item.host, item.port, item))
    for h in _candidate_hosts():
        key = (h, port)
        if key not in seen:
            probe_targets.append((h, port, None))

    found: list[DiscoveredUpstreamHost] = []
    with ThreadPoolExecutor(max_workers=min(16, max(1, len(probe_targets)))) as pool:
        future_map = [
            (pool.submit(_probe_tls_host, h, p, timeout), h, p, mdns_item)
            for h, p, mdns_item in probe_targets
        ]
        for fut, h, p, mdns_item in future_map:
            res = fut.result()
            if mdns_item is not None:
                cert_dns = res[1] if res is not None else ""
                found.append(
                    DiscoveredUpstreamHost(
                        host=mdns_item.host,
                        port=mdns_item.port,
                        server_name=cert_dns,
                        service_name=mdns_item.service_name,
                        via_mdns=True,
                    )
                )
            elif res is not None:
                found.append(DiscoveredUpstreamHost(host=h, port=p, server_name=res[1], via_mdns=False))
    return found


def resolve_upstream_tls_host(
    certs_dir: Path | None = None,
    *,
    port: int = 15215,
    timeout: float = 0.35,
    role: str = "robotarm",
) -> DiscoveredUpstreamHost | None:
    """Auto-discover an upstream DataHub TLS endpoint, preferring one trusted by rootCA.crt."""
    found = discover_upstream_tls_hosts(port=port, timeout=timeout, role=role)
    if not found:
        return None
    ca_path = (Path(certs_dir) if certs_dir is not None else default_upstream_identity_dir()) / "rootCA.crt"
    if ca_path.is_file():
        for item in found:
            try:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.hostname_checks_common_name = False
                ctx.load_verify_locations(cafile=str(ca_path))
                with socket.create_connection((item.host, item.port), timeout=timeout) as raw:
                    with ctx.wrap_socket(raw, server_hostname=item.server_name or item.host):
                        return item
            except OSError:
                continue
    return found[0]


def probe_upstream_mtls(
    certs_dir: Path | None,
    host: str,
    port: int = 15215,
    *,
    server_name: str = "",
    password: str = "",
    timeout: float = 0.5,
) -> tuple[bool, str]:
    """Try an upstream mTLS handshake and return (ok, error_detail)."""
    target_host = (host or "").strip()
    if not target_host:
        return False, "未指定或未发现上游主机"
    ca_path, cert_path, key_path = resolve_upstream_identity_files(certs_dir)
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.hostname_checks_common_name = False
        load_identity(ctx, ca_path, cert_path, key_path, password, '上游客户端')
    except (ValueError, OSError) as exc:
        return False, str(exc)
    try:
        with socket.create_connection((target_host, int(port)), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=(server_name or target_host)):
                return True, ""
    except Exception as exc:
        return False, connection_detail('检测上游', target_host, port, exc, server_name or target_host)
