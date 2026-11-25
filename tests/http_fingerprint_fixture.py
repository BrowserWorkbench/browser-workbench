"""Synthetic TLS/H2 observer: records the actual ClientHello and request frames."""

import datetime
import gzip
import hashlib
import ipaddress
import json
from pathlib import Path
import socket
import ssl
import struct
import threading
import zlib

COMPRESSED_BODY = b'{"encoding":"fixture","message":"workbench-compressed-fixture","value":42}'
# A fixed Brotli frame keeps the observer independent of optional Python decoders.
BROTLI_FRAME = bytes.fromhex(
    "1b49003804fef396facbae98742de21b4530369b01871cb0b6051e9c29c144820d388bf470c301f4"
    "3c063e4e1b779f2502018ecdac59ba7df652357113a4f801"
)

# Generated with zstandard 0.25.0, the mitmproxy 12.2.3 encoder. Each sample
# concatenates two frames without declared decompressed content sizes.
ZSTD_BODY = b'{"encoding":"zstd","message":"workbench-zstd-fixture","value":42}'
ZSTD_FRAMES = bytes.fromhex(
    "28b52ffd0000f900007b22656e636f64696e67223a227a737464222c226d657373616765223a2277"
    "28b52ffd00001101006f726b62656e63682d7a7374642d66697874757265222c2276616c7565223a34327d"
)
ZSTD_LARGE_FRAMES = bytes.fromhex(
    "28b52ffd00305500001078780100fb7f1d600128b52ffd00305500001078780100fb7f1d6001"
)


def response_payload(path, observed):
    encoding = path.strip("/")
    if encoding in {"gzip", "deflate", "br"}:
        body = {
            "gzip": gzip.compress(COMPRESSED_BODY, mtime=0),
            "deflate": zlib.compress(COMPRESSED_BODY),
            "br": BROTLI_FRAME,
        }[encoding]
        return body, [("content-encoding", encoding)]
    if path.startswith("/zstd"):
        body = (
            ZSTD_LARGE_FRAMES
            if path.startswith("/zstd-large")
            else b"not a zstd frame"
            if path.startswith("/zstd-invalid")
            else ZSTD_FRAMES
        )
        return body, [("content-encoding", "zstd")]
    return json.dumps(observed).encode(), []


def client_hello(data):
    def vector(data, offset, width=2):
        size = int.from_bytes(data[offset : offset + width], "big")
        start = offset + width
        return data[start : start + size], start + size

    def integers(data):
        return [int.from_bytes(data[i : i + 2], "big") for i in range(0, len(data), 2)]

    def grease(value):
        return value & 0x0F0F == 0x0A0A and value >> 8 == value & 0xFF

    hello = data[9:]
    version = int.from_bytes(hello[:2], "big")
    _, pos = vector(hello, 34, 1)
    ciphers, pos = vector(hello, pos)
    _, pos = vector(hello, pos, 1)
    extensions, _ = vector(hello, pos)
    ids, groups, formats = [], [], []
    pos = 0
    while pos < len(extensions):
        kind = int.from_bytes(extensions[pos : pos + 2], "big")
        payload, pos = vector(extensions, pos + 2)
        if not grease(kind):
            ids.append(kind)
        if kind == 10:
            groups = [v for v in integers(vector(payload, 0)[0]) if not grease(v)]
        elif kind == 11:
            formats = list(vector(payload, 0, 1)[0])
    fields = [
        str(version),
        "-".join(map(str, filter(lambda v: not grease(v), integers(ciphers)))),
        "-".join(map(str, ids)),
        "-".join(map(str, groups)),
        "-".join(map(str, formats)),
    ]
    raw = ",".join(fields)
    fields[2] = "-".join(map(str, sorted(ids)))
    return {
        "ja3": raw,
        "ja3_hash": hashlib.md5(raw.encode()).hexdigest(),
        "ja3n": ",".join(fields),
        "extensions": ids,
    }


class FingerprintServer:
    def __init__(self, directory, certificate_name="localhost"):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.cert, self.key = directory / "fixture.crt", directory / "fixture.key"
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, certificate_name)])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(private.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
                ),
                False,
            )
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(private, hashes.SHA256())
        )
        self.cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self.key.write_bytes(
            private.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.cert, self.key)
        self.context.set_alpn_protocols(["h2", "http/1.1"])
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.url = f"https://localhost:{self.port}"
        self.stopped = threading.Event()
        self.observations = []
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=3)
        self.socket.close()

    def serve(self):
        while not self.stopped.is_set():
            try:
                client, _ = self.socket.accept()
            except socket.timeout:
                continue
            threading.Thread(target=self.handle, args=(client,), daemon=True).start()

    def handle(self, client):
        try:
            client.settimeout(5)
            header = client.recv(5, socket.MSG_PEEK | socket.MSG_WAITALL)
            if len(header) != 5:
                return
            size = struct.unpack("!H", header[3:])[0] + 5
            observed = client_hello(client.recv(size, socket.MSG_PEEK | socket.MSG_WAITALL))
            with self.context.wrap_socket(client, server_side=True) as connection:
                observed["alpn"] = connection.selected_alpn_protocol()
                observed["negotiated_tls"] = connection.version()
                if observed["alpn"] == "h2":
                    self.http2(connection, observed)
                else:
                    self.http1(connection, observed)
        except (OSError, ValueError):
            pass
        finally:
            client.close()

    def http2(self, connection, observed):
        import h2.config
        import h2.connection
        import h2.events

        protocol = h2.connection.H2Connection(
            h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
        )
        protocol.initiate_connection()
        connection.sendall(protocol.data_to_send())
        streams = {}
        settings = None
        while True:
            data = connection.recv(65536)
            if not data:
                return
            for event in protocol.receive_data(data):
                if isinstance(event, h2.events.RemoteSettingsChanged) and settings is None:
                    settings = [[int(k), v.new_value] for k, v in event.changed_settings.items()]
                elif isinstance(event, h2.events.WindowUpdated) and event.stream_id == 0:
                    observed["window_update"] = event.delta
                elif isinstance(event, h2.events.RequestReceived):
                    streams[event.stream_id] = {"headers": event.headers, "body": bytearray()}
                elif isinstance(event, h2.events.DataReceived):
                    streams[event.stream_id]["body"].extend(event.data)
                    protocol.acknowledge_received_data(
                        event.flow_controlled_length, event.stream_id
                    )
                elif isinstance(event, h2.events.StreamEnded):
                    stream = streams.pop(event.stream_id)
                    request = {
                        **observed,
                        "headers": stream["headers"],
                        "http2_settings": settings,
                        "body": stream["body"].decode(errors="replace"),
                    }
                    self.observations.append(request)
                    response, extra = response_payload(
                        dict(stream["headers"]).get(":path", "/"), request
                    )
                    protocol.send_headers(
                        event.stream_id,
                        [
                            (":status", "200"),
                            ("content-type", "application/json"),
                            ("content-length", str(len(response))),
                            *extra,
                        ],
                    )
                    protocol.send_data(event.stream_id, response, end_stream=True)
                    # Keep consuming control frames and subsequent streams. Closing
                    # with unread TLS data can reset TCP before the proxy reads the
                    # response, producing intermittent "peer closed connection" 502s.
                elif isinstance(event, h2.events.StreamReset):
                    streams.pop(event.stream_id, None)
                elif isinstance(event, h2.events.ConnectionTerminated):
                    return
            connection.sendall(protocol.data_to_send())

    def http1(self, connection, observed):
        stream = connection.makefile("rb")
        request = stream.readline().decode().strip().split(" ")
        headers = []
        while line := stream.readline().strip():
            name, value = line.decode().split(":", 1)
            headers.append([name.lower(), value.strip()])
        mapping = dict(headers)
        length = int(mapping.get("content-length", 0))
        observed.update(
            headers=headers, method=request[0], body=stream.read(length).decode(errors="replace")
        )
        self.observations.append(observed)
        status = "200 OK"
        extra = ""
        if request[1].startswith("/redirect"):
            status, extra = "302 Found", "Location: /final\r\n"
        elif request[1].startswith("/deny"):
            status = "403 Forbidden"
        payload, response_headers = response_payload(request[1], observed)
        if request[1].startswith("/large"):
            payload = b"x" * 65536
        extra += "".join(f"{key}: {value}\r\n" for key, value in response_headers)
        connection.sendall(
            (
                f"HTTP/1.1 {status}\r\nContent-Length: {len(payload)}\r\n"
                f"Content-Type: application/json\r\n{extra}Connection: close\r\n\r\n"
            ).encode()
            + payload
        )


if __name__ == "__main__":
    import argparse
    import time

    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    server = FingerprintServer(args.directory)
    (args.directory / "ready.json").write_text(
        json.dumps({"url": server.url, "ca": str(server.cert)})
    )
    try:
        while True:
            time.sleep(1)
    finally:
        server.close()
