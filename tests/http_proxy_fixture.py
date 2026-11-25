"""A synthetic loopback CONNECT proxy that never terminates the tunneled TLS."""

import ipaddress
import select
import socket
import threading
from urllib.parse import urlsplit


class HTTPConnectProxy:
    def __init__(self):
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.requests = []
        self.connections = self.requests
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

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
        with client:
            try:
                client.settimeout(5)
                header = bytearray()
                while not header.endswith(b"\r\n\r\n"):
                    chunk = client.recv(1)
                    if not chunk or len(header) >= 65536:
                        return
                    header.extend(chunk)
                lines = header.decode("iso-8859-1").split("\r\n")
                method, authority, _ = lines[0].split(" ")
                request = {
                    "method": method,
                    "authority": authority,
                    "headers": [line.split(": ", 1) for line in lines[1:] if line],
                    "connected": False,
                }
                self.requests.append(request)
                destination = urlsplit("//" + authority)
                host, port = destination.hostname, destination.port
                if method != "CONNECT" or not port or not host:
                    raise ValueError("Only CONNECT with an explicit port is supported")
                if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                    raise ValueError("Fixture proxy only permits loopback destinations")
                with socket.create_connection((host, port), timeout=5) as upstream:
                    request["connected"] = True
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    while not self.stopped.is_set():
                        readable, _, _ = select.select([client, upstream], [], [], 0.2)
                        for source in readable:
                            data = source.recv(65536)
                            if not data:
                                return
                            (upstream if source is client else client).sendall(data)
            except (OSError, ValueError):
                return


TunnelProxy = HTTPConnectProxy


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    import time

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready", required=True, type=Path)
    args = parser.parse_args()
    with HTTPConnectProxy() as proxy:
        args.ready.parent.mkdir(parents=True, exist_ok=True)
        args.ready.write_text(json.dumps({"url": proxy.url}))
        while True:
            # Snapshot only synthetic CONNECT metadata for the container smoke.
            temporary = args.ready.with_suffix(".requests.tmp")
            temporary.write_text(json.dumps(proxy.requests))
            temporary.replace(args.ready.with_suffix(".requests.json"))
            time.sleep(0.05)
