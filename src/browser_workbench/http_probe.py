"""One-shot community curl_cffi requests; no browser or capture configuration changes."""

from __future__ import annotations

import argparse
import base64
from dataclasses import fields
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import uuid

CAPTURE_PROXY = "http://127.0.0.1:8080"
CAPTURE_CA = "/data/ca/ca-bundle.crt"
MAX_SPEC = 8 * 1024 * 1024
HTTP_VERSIONS = {"v1", "v1.1", "v2", "v2tls", "v3", "v3only"}
BACKENDS = ("curl_cffi", "requests-go")
ALLOWED = {
    "backend",
    "url",
    "method",
    "headers",
    "json",
    "data",
    "data_base64",
    "impersonate",
    "ja3",
    "akamai",
    "extra_fp",
    "perk",
    "http_version",
    "default_headers",
    "route",
    "proxy",
    "verify",
    "timeout",
    "allow_redirects",
    "max_redirects",
    "max_body_bytes",
}


class ProbeError(ValueError):
    pass


def dependencies():
    try:
        import curl_cffi
    except ImportError:
        raise ProbeError(
            "curl_cffi is missing; rebuild with the http extra or use a private uv environment"
        ) from None
    return curl_cffi


def profiles(backend="curl_cffi"):
    if backend == "requests-go":
        from . import go_probe

        return go_probe.profiles()
    if backend != "curl_cffi":
        raise ProbeError("unsupported HTTP backend")
    library = dependencies()
    from curl_cffi.fingerprints import NATIVE_IMPERSONATE_TARGETS
    from curl_cffi.requests.impersonate import REAL_TARGET_MAP

    curl = library.Curl()
    try:
        version = curl.version().decode()
    finally:
        curl.close()
    return {
        "ok": True,
        "backend": "curl_cffi",
        "edition": "community",
        "curl_cffi_version": library.__version__,
        "libcurl": version,
        "profiles": [dict(p) for p in NATIVE_IMPERSONATE_TARGETS],
        "aliases": dict(REAL_TARGET_MAP),
        "source": "bundled-native-profiles",
        "automatic_updates": False,
    }


def number(value, minimum, maximum, name, *, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProbeError(f"invalid {name}")
    if not minimum <= value <= maximum or integer and not isinstance(value, int):
        raise ProbeError(f"invalid {name}")
    return value


def prepare(spec):
    library = dependencies()
    if not isinstance(spec, dict) or set(spec) - ALLOWED:
        raise ProbeError(
            "request must be an object with supported fields; JA4 hashes are not input fingerprints"
        )
    url = spec.get("url")
    if not isinstance(url, str) or any(ord(c) < 32 for c in url):
        raise ProbeError("url must be an HTTP(S) URL")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ProbeError("use an HTTP(S) URL without embedded credentials")
    method = spec.get("method", "GET")
    if not isinstance(method, str) or not re.fullmatch("[A-Za-z]{1,16}", method):
        raise ProbeError("invalid HTTP method")
    method = method.upper()
    catalog = profiles()
    known = {p["target_name"]: p for p in catalog["profiles"]}
    custom = any(name in spec for name in ("ja3", "akamai", "extra_fp", "perk"))
    requested = spec.get("impersonate", None if custom else "chrome")
    if requested is not None and not isinstance(requested, str):
        raise ProbeError("impersonate must be a native profile name or null")
    resolved = catalog["aliases"].get(requested, requested)
    if resolved is not None and resolved not in known:
        raise ProbeError(
            "profile is not bundled in this community version; use http profiles to list native targets"
        )
    version = spec.get("http_version", "v2")
    if version not in HTTP_VERSIONS:
        raise ProbeError("unsupported http_version")
    if version.startswith("v3") and resolved and not known[resolved]["h3_fingerprints"]:
        raise ProbeError("this native profile has no dedicated HTTP/3 fingerprint")
    for name in ("ja3", "akamai", "perk"):
        if name in spec and (not isinstance(spec[name], str) or not spec[name].strip()):
            raise ProbeError(f"{name} must be a nonempty fingerprint string")
    if "ja3" in spec and not re.fullmatch(r"\d+(?:,(?:\d+(?:-\d+)*)?){4}", spec["ja3"]):
        raise ProbeError("ja3 requires five comma-separated numeric fields, not a hash")
    if "akamai" in spec and len(spec["akamai"].split("|")) != 4:
        raise ProbeError("akamai requires SETTINGS|WINDOW_UPDATE|PRIORITY|PSEUDO_HEADER_ORDER")
    if "perk" in spec and not version.startswith("v3"):
        raise ProbeError("perk requires an explicit HTTP/3 selection")
    if "extra_fp" in spec:
        from curl_cffi.requests.impersonate import ExtraFingerprints

        extra = spec["extra_fp"]
        if not isinstance(extra, dict) or set(extra) - {f.name for f in fields(ExtraFingerprints)}:
            raise ProbeError("extra_fp contains unsupported fields")
    for name in ("allow_redirects", "default_headers"):
        if name in spec and not isinstance(spec[name], bool):
            raise ProbeError(f"{name} must be boolean")
    headers = spec.get("headers", {})
    items = list(headers.items()) if isinstance(headers, dict) else headers
    if not isinstance(items, list):
        raise ProbeError("headers must be an object or an ordered list of pairs")
    for pair in items:
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(isinstance(v, str) for v in pair)
        ):
            raise ProbeError("invalid header pair")
        if not pair[0] or any(c in pair[0] + pair[1] for c in "\r\n\x00"):
            raise ProbeError("invalid header characters")
    bodies = [key for key in ("json", "data", "data_base64") if key in spec]
    if len(bodies) > 1:
        raise ProbeError("choose exactly one request body representation")
    if "data" in spec and not isinstance(spec["data"], str):
        raise ProbeError("data must be a string; use data_base64 for binary data")
    body = {}
    if bodies:
        key = bodies[0]
        try:
            body["data" if key == "data_base64" else key] = (
                base64.b64decode(spec[key], validate=True) if key == "data_base64" else spec[key]
            )
        except (ValueError, TypeError):
            raise ProbeError("invalid base64 request body") from None
    route = spec.get("route", "direct")
    if route not in {"direct", "proxy", "capture"}:
        raise ProbeError("route must be direct, proxy or capture")
    if route != "proxy" and "proxy" in spec:
        raise ProbeError("an explicit proxy requires route=proxy")
    proxy = ""
    if route == "proxy":
        proxy = spec.get("proxy")
        if (
            not isinstance(proxy, str)
            or urlsplit(proxy).scheme not in {"http", "https", "socks5", "socks5h"}
            or not urlsplit(proxy).hostname
        ):
            raise ProbeError("proxy requires an HTTP(S) or SOCKS5 URL")
    elif route == "capture":
        if version.startswith("v3"):
            raise ProbeError(
                "Workbench interception does not preserve HTTP/3; choose a direct or compatible proxy route"
            )
        proxy = CAPTURE_PROXY
    import certifi

    verify = spec.get("verify", CAPTURE_CA if route == "capture" else certifi.where())
    if verify is True:
        verify = CAPTURE_CA if route == "capture" else certifi.where()
    if (
        not isinstance(verify, (bool, str))
        or isinstance(verify, str)
        and not Path(verify).is_file()
    ):
        raise ProbeError("verify must be a boolean or an existing CA bundle on the execution host")
    timeout = number(spec.get("timeout", 30), 0.1, 120, "timeout")
    limit = number(
        spec.get("max_body_bytes", 8 * 1024 * 1024),
        1,
        64 * 1024 * 1024,
        "max_body_bytes",
        integer=True,
    )
    redirects = number(spec.get("max_redirects", 5), 0, 20, "max_redirects", integer=True)
    kwargs = {
        "impersonate": resolved,
        "http_version": "v1" if version == "v1.1" else version,
        # JSON ordered pairs are lists; curl_cffi's Headers accepts tuple pairs.
        "headers": [tuple(pair) for pair in items],
        "default_headers": spec.get("default_headers", True),
        "verify": verify,
        "allow_redirects": spec.get("allow_redirects", False),
        "max_redirects": redirects,
        "timeout": timeout,
        "proxies": {"all": proxy},
        **body,
    }
    kwargs.update({key: spec[key] for key in ("ja3", "akamai", "extra_fp", "perk") if key in spec})
    options = {
        library.CurlOpt.PROXY: proxy,
        library.CurlOpt.NOPROXY: "",
        library.CurlOpt.PROTOCOLS_STR: "http,https",
        library.CurlOpt.REDIR_PROTOCOLS_STR: "http,https",
    }
    if version in {"v1", "v1.1"}:
        options[library.CurlOpt.HTTP_VERSION] = library.CurlHttpVersion.V1_1
    summary = {
        "backend": "curl_cffi",
        "edition": "community",
        "curl_cffi_version": catalog["curl_cffi_version"],
        "libcurl": catalog["libcurl"],
        "method": method,
        "origin": f"{parsed.scheme}://{parsed.netloc}",
        "route": route,
        "profile_requested": requested,
        "profile_resolved": resolved,
        "profile_platform": known[resolved]["os"] if resolved else None,
        "custom_fingerprint": custom,
        "requested_http_version": version,
        "tls_verification": verify is not False,
        "origin_tls_fingerprint": (
            {
                "direct": "curl_cffi",
                "capture": "mitmproxy",
                "proxy": "depends-on-proxy-interception",
            }[route]
            if parsed.scheme == "https"
            else "not-applicable-http"
        ),
        "fingerprint_verified": False,
    }
    return library, method, url, kwargs, options, limit, summary


def write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def request(spec, output):
    backend = spec.get("backend", "curl_cffi") if isinstance(spec, dict) else "curl_cffi"
    if backend == "requests-go":
        from . import go_probe

        return go_probe.request(spec, output)
    if backend != "curl_cffi":
        raise ProbeError("unsupported HTTP backend")
    library, method, url, kwargs, options, limit, result = prepare(spec)
    output = Path(output).expanduser().absolute()
    previous = os.umask(0o077)
    try:
        output.mkdir(parents=True, exist_ok=False, mode=0o700)
    finally:
        os.umask(previous)
    result["output_dir"] = str(output)
    partial = output / "body.partial"
    count = 0
    checksum = hashlib.sha256()
    truncated = False
    try:
        with library.Session(trust_env=False, retry=0, curl_options=options) as client:
            with client.stream(method, url, **kwargs) as response:
                with os.fdopen(
                    os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                ) as stream:
                    for chunk in response.iter_content():
                        part = chunk[: limit - count]
                        stream.write(part)
                        checksum.update(part)
                        count += len(part)
                        if len(part) != len(chunk):
                            truncated = True
                            break
                actual = library.CurlHttpVersion(response.http_version).name
                result.update(
                    ok=True,
                    status_code=response.status_code,
                    actual_http_version=actual,
                    http_success=200 <= response.status_code < 400,
                    body_bytes=count,
                    body_sha256=checksum.hexdigest(),
                    body_truncated=truncated,
                )
                details = {
                    **result,
                    "url": response.url,
                    "headers": list(response.headers.multi_items()),
                    "fingerprint_options": {
                        k: spec[k] for k in ("ja3", "akamai", "extra_fp", "perk") if k in spec
                    },
                }
                write_private(
                    output / "response.json",
                    (json.dumps(details, ensure_ascii=False, indent=2) + "\n").encode(),
                )
                partial.rename(output / "body.bin")
    except Exception as exc:
        code = getattr(exc, "code", None)
        result.update(
            ok=False,
            error={
                "type": type(exc).__name__,
                "code": code if isinstance(code, int) else None,
                "message": "request failed; check CA, protocol, route and selected fingerprint",
            },
        )
        write_private(output / "error.json", (json.dumps(result, indent=2) + "\n").encode())
    return result


def execute(payload):
    if payload.get("action") == "profiles":
        return profiles(payload.get("backend", "curl_cffi"))
    if payload.get("action") == "request":
        spec = payload["spec"]
        if "backend" in payload:
            if (
                not isinstance(spec, dict)
                or spec.get("backend", payload["backend"]) != payload["backend"]
            ):
                raise ProbeError("backend flag conflicts with request specification")
            spec = {**spec, "backend": payload["backend"]}
        return request(spec, Path("/data/http") / uuid.uuid4().hex)
    raise ProbeError("unknown HTTP probe action")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    catalog = commands.add_parser("profiles")
    catalog.add_argument("--backend", choices=BACKENDS, default="curl_cffi")
    commands.add_parser("control")
    probe = commands.add_parser("request")
    probe.add_argument("--spec", required=True, help="JSON file, or - for stdin")
    probe.add_argument("--output", required=True, type=Path, help="new private result directory")
    args = parser.parse_args()
    try:
        if args.command == "profiles":
            result = profiles(args.backend)
        else:
            if args.command == "control" or args.spec == "-":
                data = sys.stdin.buffer.read(MAX_SPEC + 1)
            else:
                with Path(args.spec).open("rb") as stream:
                    data = stream.read(MAX_SPEC + 1)
            if len(data) > MAX_SPEC:
                raise ProbeError("request specification exceeds 8 MiB")
            payload = json.loads(data)
            result = (
                execute(payload) if args.command == "control" else request(payload, args.output)
            )
    except ProbeError as exc:
        result = {"ok": False, "error": {"type": "ConfigurationError", "message": str(exc)}}
    except Exception:
        result = {
            "ok": False,
            "error": {"type": "InputError", "message": "invalid input or unavailable output path"},
        }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") and result.get("http_success", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
