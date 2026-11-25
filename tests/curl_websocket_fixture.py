"""Loopback WSS fixture for the upstream curl_cffi WebSocket API."""

import base64
import asyncio
import hashlib
import json
import os
from pathlib import Path
import struct
import threading

from http_fingerprint_fixture import FingerprintServer

TEXT_MESSAGE = "workbench websocket \u4f60\u597d"
BINARY_MESSAGE = b"\x00\xffworkbench\x80\x00"
CLOSE_REASON = b"fixture-done"


class WebSocketServer(FingerprintServer):
    """Reuse the TLS observer and generated CA, with a minimal RFC 6455 peer."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.Lock()
        # Distinct issuer subjects let OpenSSL find both synthetic self-signed
        # certificates when HTTP and WSS share the proxy's trusted CA bundle.
        super().__init__(directory, certificate_name="workbench-wss-fixture")
        self.context.set_alpn_protocols(["http/1.1"])
        self.url = f"wss://localhost:{self.port}"

    def save(self):
        # Readers in the container smoke see only complete synthetic snapshots.
        with self.lock:
            temporary = self.directory / "observations.tmp"
            temporary.write_text(json.dumps(self.observations))
            temporary.replace(self.directory / "observations.json")

    @staticmethod
    def send_frame(connection, opcode, payload, final=True):
        size = len(payload)
        header = bytes([(0x80 if final else 0) | opcode])
        if size < 126:
            header += bytes([size])
        elif size < 65536:
            header += b"\x7e" + struct.pack("!H", size)
        else:
            header += b"\x7f" + struct.pack("!Q", size)
        connection.sendall(header + payload)

    @staticmethod
    def read_frame(stream):
        def exact(size):
            result = stream.read(size)
            if len(result) != size:
                raise OSError("WebSocket peer closed during a frame")
            return result

        first, second = exact(2)
        if not second & 0x80:
            raise ValueError("Client WebSocket frames must be masked")
        size = second & 0x7F
        if size == 126:
            size = struct.unpack("!H", exact(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", exact(8))[0]
        if size > 1024 * 1024:
            raise ValueError("Synthetic WebSocket frame exceeded fixture limit")
        mask = exact(4)
        payload = exact(size)
        return first & 0x0F, bytes(value ^ mask[i % 4] for i, value in enumerate(payload))

    def http1(self, connection, observed):
        stream = connection.makefile("rb")
        request = stream.readline().decode().strip().split(" ")
        headers = []
        while line := stream.readline().strip():
            name, value = line.decode().split(":", 1)
            headers.append([name.lower(), value.strip()])
        mapping = dict(headers)
        if len(request) != 3 or mapping.get("upgrade", "").lower() != "websocket":
            raise ValueError("Expected a WebSocket upgrade")
        accept = base64.b64encode(
            hashlib.sha1(
                (mapping["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()
        ).decode()
        if request[1] != "/stall-tls-before-upgrade":
            connection.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
        observed.update(path=request[1], headers=headers, messages=[])
        self.observations.append(observed)
        self.save()
        if request[1] in {"/stall-tls-before-upgrade", "/stall-tls-after-upgrade"}:
            # A readable socket needn't contain a complete encrypted record.
            # Keep the body pending until fixture cleanup, without changing TLS code.
            os.write(connection.fileno(), b"\x17\x03\x03\x00\x40")
            self.stopped.wait(10)
            return
        self.send_frame(
            connection,
            1,
            json.dumps(
                {key: value for key, value in observed.items() if key != "messages"}
            ).encode(),
        )
        if request[1] == "/server-close":
            self.send_frame(connection, 8, struct.pack("!H", 1000) + b"server-finished")
        while True:
            opcode, payload = self.read_frame(stream)
            observed["messages"].append({"opcode": opcode, "hex": payload.hex()})
            if opcode == 8:
                observed["close_code"] = struct.unpack("!H", payload[:2])[0] if payload else 1005
                observed["close_reason"] = payload[2:].decode()
                self.save()
                if request[1] != "/server-close":
                    self.send_frame(connection, 8, payload)
                return
            self.save()
            if opcode == 1:
                # Split the fixture's final UTF-8 character across two frames.
                middle = max(1, len(payload) - 1)
                self.send_frame(connection, 1, payload[:middle], final=False)
                self.send_frame(connection, 0, payload[middle:])
            elif opcode == 2:
                self.send_frame(connection, 2, payload)
            elif opcode == 9:
                self.send_frame(connection, 10, payload)


def exchange(url, ca, proxy=None):
    """Use only the public synchronous API; verification stays enabled."""
    from curl_cffi import CurlHttpVersion, CurlOpt, CurlWsFlag, Session

    with Session(trust_env=False, impersonate="chrome") as session:
        with session.ws_connect(
            url,
            verify=str(ca),
            proxy=proxy,
            curl_options={CurlOpt.NOPROXY: ""} if proxy else None,
            http_version=CurlHttpVersion.V1_1,
            timeout=5,
        ) as ws:
            observed = json.loads(ws.recv_str(timeout=5))
            ws.send(TEXT_MESSAGE, CurlWsFlag.TEXT, timeout=5)
            payload, flags = ws.recv(timeout=5)
            assert payload == TEXT_MESSAGE.encode() and flags & CurlWsFlag.TEXT, (payload, flags)
            ws.send(BINARY_MESSAGE, CurlWsFlag.BINARY, timeout=5)
            payload, flags = ws.recv(timeout=5)
            assert payload == BINARY_MESSAGE and flags & CurlWsFlag.BINARY, (payload, flags)
            ws.close(1000, CLOSE_REASON)
            assert ws.closed
    return observed


def exchange_websockets(url, ca, proxy=None, timeout=5):
    """Exercise the Workbench WebSocket dependency against the same WSS peer."""
    return asyncio.run(_exchange_websockets(url, ca, proxy, timeout))


async def _exchange_websockets(url, ca, proxy, timeout):
    import ssl
    from websockets.asyncio.client import connect

    context = ssl.create_default_context(cafile=str(ca))
    context.set_alpn_protocols(["http/1.1"])
    async with connect(
        url,
        ssl=context,
        proxy=proxy,
        compression=None,
        open_timeout=timeout,
        close_timeout=timeout,
    ) as ws:
        observed = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        await ws.send(TEXT_MESSAGE)
        assert await asyncio.wait_for(ws.recv(), timeout) == TEXT_MESSAGE
        await ws.send(BINARY_MESSAGE)
        assert await asyncio.wait_for(ws.recv(), timeout) == BINARY_MESSAGE
        await asyncio.wait_for(await ws.ping(b"workbench"), timeout)
        await ws.close(1000, CLOSE_REASON.decode())
        assert ws.close_code == 1000 and ws.close_reason == CLOSE_REASON.decode()
    return observed


if __name__ == "__main__":
    import argparse
    import time

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    server = WebSocketServer(args.directory)
    (args.directory / "ready.json").write_text(
        json.dumps({"url": server.url, "ca": str(server.cert)})
    )
    try:
        while True:
            time.sleep(1)
    finally:
        server.close()
