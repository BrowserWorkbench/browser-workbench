"""Original local fixture: one-round cookies and saved Webpack assets; no external targets."""

import argparse, json, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs


def sign(seed):
    n = 2166136261
    for c in seed:
        n = ((n ^ ord(c)) * 16777619) & 0xFFFFFFFF
    return "v1." + seed + "." + str((n ^ 7) & 0xFFFFFFFF)


ALGORITHM = """globalThis.cookieSign=function(seed){let n=2166136261;for(const c of seed)n=Math.imul(n^c.charCodeAt(0),16777619);return 'v1.'+seed+'.'+((n^7)>>>0);};"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    rounds = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            mode = query.get("mode", ["good"])[0]
            nonce = query.get("nonce", [""])[0]
            headers = []
            status = 200
            mime = "text/html"
            if url.path == "/challenge":
                nonce = uuid.uuid4().hex
                rounds[nonce] = {"used": False, "mode": mode}
                headers.append(("Set-Cookie", "token=; Max-Age=0; Path=/"))
                if mode == "httponly":
                    headers.append(("Set-Cookie", "token=" + sign(nonce) + "; Path=/; HttpOnly"))
                body = f'<html><meta data-seed="{nonce}"><script src="/challenge.js?nonce={nonce}&mode={mode}"></script></html>'.encode()
            elif url.path == "/challenge.js":
                mime = "application/javascript"
                code = (
                    ALGORITHM
                    + f"\nconst nonce={json.dumps(nonce)},mode={json.dumps(mode)};const value=cookieSign(nonce);"
                )
                if mode != "httponly":
                    code += 'document.cookie="token="+value+(mode==="badvalue"?"bad":"")+"; Path="+(mode==="badpath"?"/else":"/");'
                code += 'fetch("/api?nonce="+nonce+"&mode="+mode).then(r=>r.json()).then(v=>globalThis.business=v);'
                body = code.encode()
            elif url.path == "/api" and mode == "redirect":
                status = 302
                headers.append(("Location", "/result?nonce=" + nonce + "&mode=" + mode))
                body = b""
            elif url.path in ["/api", "/result"]:
                mime = "application/json"
                values = [
                    x.strip().split("=", 1)[1]
                    for x in self.headers.get("Cookie", "").split(";")
                    if x.strip().startswith("token=")
                ]
                state = rounds.get(nonce)
                ok = bool(state and not state["used"] and values == [sign(nonce)])
                if state:
                    state["used"] = True
                body = json.dumps({"ok": ok, "nonce": nonce, "value": 19 if ok else None}).encode()
            elif url.path in ["/webpack4", "/webpack5"]:
                major = url.path[-1]
                body = f'<html><script src="/w{major}/main.js"></script></html>'.encode()
            elif url.path.startswith(("/w4/", "/w5/")):
                major = url.path[2]
                name = Path(url.path).name
                file = args.assets / ("dist" + major) / name
                if name not in ["main.js", "lazy.js"] or not file.exists():
                    status = 404
                    body = b"missing"
                else:
                    mime = "application/javascript"
                    body = file.read_bytes()
            else:
                body = b"<html>fixture ready</html>"
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
