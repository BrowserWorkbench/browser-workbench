"""Opt-in requests-go probes, isolated per request for native state and CA selection."""

from __future__ import annotations

import base64
import copy
import contextlib
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import uuid
from urllib.parse import urljoin, urlsplit

from .http_probe import CAPTURE_CA, CAPTURE_PROXY, MAX_SPEC, ProbeError, number, write_private

ALIASES = {
    "chrome": "TLS_CHROME_LATEST",
    "firefox": "TLS_FIREFOX_LATEST",
    "edge": "TLS_EDGE_LATEST",
    "safari": "TLS_SAFARI_MAC_OS_18_3",
    "safari_ios": "TLS_SAFARI_IOS_18_3_1",
}
ALLOWED = {
    "backend",
    "url",
    "method",
    "headers",
    "json",
    "data",
    "data_base64",
    "impersonate",
    "tls_config",
    "fingerprint_snapshot",
    "http_version",
    "route",
    "proxy",
    "verify",
    "timeout",
    "allow_redirects",
    "max_redirects",
    "max_body_bytes",
}
CONFIG_KEYS = {
    "ja3",
    "random_ja3",
    "headers_order",
    "un_changed_header_key",
    "pseudo_header_order",
    "tls_extensions",
    "http2_settings",
}
EXT_KEYS = {
    "supported_signature_algorithms",
    "cert_compression_algo",
    "record_size_limit",
    "supported_delegated_credentials_algorithms",
    "supported_versions",
    "psk_key_exchange_modes",
    "signature_algorithms_cert",
    "key_share_curves",
    "not_used_grease",
    "client_hello_hex_stream",
}
H2_KEYS = {
    "settings",
    "settings_ack",
    "settings_order",
    "connection_flow",
    "headers_id",
    "header_priority",
    "priority_frames",
}
HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def expected_version():
    try:
        requirements = [
            value.partition(";")[0]
            for value in importlib.metadata.requires("browser-workbench") or ()
            if re.search(r"extra\s*==\s*['\"]http-go['\"]", value.partition(";")[2])
        ]
    except importlib.metadata.PackageNotFoundError:
        # A source checkout can run without installing this dependency-free control package.
        try:
            project = Path(__file__).resolve().parents[2] / "pyproject.toml"
            requirements = tomllib.loads(project.read_text())["project"]["optional-dependencies"][
                "http-go"
            ]
        except (OSError, ValueError, KeyError):
            return None
    for requirement in requirements:
        match = re.fullmatch(
            r"requests[-_.]go\s*==\s*([A-Za-z0-9.!+_-]+)", requirement.strip(), re.I
        )
        if match:
            return match[1]
    return None


def validate_url(url):
    if not isinstance(url, str) or any(ord(c) < 32 for c in url):
        raise ProbeError("url must be HTTP(S)")
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ProbeError("use HTTP(S) without embedded credentials")
    try:
        parts.port
    except ValueError:
        raise ProbeError("invalid URL port") from None
    return parts


def config_overrides(value):
    if not isinstance(value, dict) or set(value) - CONFIG_KEYS:
        raise ProbeError(
            "unsupported requests-go tls_config fields; session IDs and transport options are managed"
        )
    if "ja3" in value and not (
        isinstance(value["ja3"], str)
        and len(value["ja3"]) < 16384
        and re.fullmatch(r"\d+(?:,(?:\d+(?:-\d+)*)?){4}", value["ja3"])
    ):
        raise ProbeError("ja3 requires five numeric fields, not a hash")
    if "random_ja3" in value and not isinstance(value["random_ja3"], bool):
        raise ProbeError("random_ja3 must be boolean")
    for key in ("headers_order", "un_changed_header_key", "pseudo_header_order"):
        if key in value:
            items = value[key]
            if (
                not isinstance(items, list)
                or len(items) > 128
                or any(not isinstance(x, str) for x in items)
            ):
                raise ProbeError("invalid header order")
            if key == "pseudo_header_order":
                if len(items) != 4 or set(items) != {":method", ":authority", ":scheme", ":path"}:
                    raise ProbeError(
                        "pseudo_header_order must contain each of the four request pseudo headers once"
                    )
            elif any(not HEADER.fullmatch(x) for x in items):
                raise ProbeError("invalid header order names")
    for key, allowed in (("tls_extensions", EXT_KEYS), ("http2_settings", H2_KEYS)):
        if key in value and (not isinstance(value[key], dict) or set(value[key]) - allowed):
            raise ProbeError("unsupported " + key + " fields")
    ext = value.get("tls_extensions", {})
    for key, item in ext.items():
        if item is None:
            continue
        if key == "client_hello_hex_stream":
            if item == "":  # Upstream's normal unset value.
                continue
            if (
                not isinstance(item, str)
                or len(item) > 131072
                or len(item) % 2
                or not re.fullmatch(r"[0-9a-fA-F]+", item)
            ):
                raise ProbeError("ClientHello must be an even hexadecimal string of at most 64 KiB")
        elif key == "record_size_limit":
            number(item, 0, 65535, key, integer=True)
        elif key == "not_used_grease":
            if not isinstance(item, bool):
                raise ProbeError("not_used_grease must be boolean")
        elif (
            not isinstance(item, list)
            or len(item) > 128
            or any(not isinstance(x, str) or len(x) > 128 for x in item)
        ):
            raise ProbeError("TLS extension values must be bounded lists of strings")
    h2 = value.get("http2_settings", {})
    for key in ("connection_flow", "headers_id"):
        if key in h2 and h2[key] is not None:
            number(h2[key], 0, 2**31 - 1, key, integer=True)
    if "settings" in h2:
        settings = h2["settings"]
        if not isinstance(settings, dict) or len(settings) > 64:
            raise ProbeError("invalid HTTP/2 settings")
        known = {
            "HEADER_TABLE_SIZE",
            "ENABLE_PUSH",
            "MAX_CONCURRENT_STREAMS",
            "INITIAL_WINDOW_SIZE",
            "MAX_FRAME_SIZE",
            "MAX_HEADER_LIST_SIZE",
            "NO_RFC7540_PRIORITIES",
        }
        for key, item in settings.items():
            if key not in known:
                raise ProbeError("unsupported HTTP/2 setting name")
            number(item, 0, 2**32 - 1, key, integer=True)
    if "settings_order" in h2:
        order = h2["settings_order"]
        if not isinstance(order, list) or any(not isinstance(x, str) for x in order):
            raise ProbeError("invalid settings_order")
        if (
            "settings" not in h2
            or len(order) != len(h2["settings"])
            or set(order) != set(h2["settings"])
        ):
            raise ProbeError(
                "supply settings and settings_order together without omissions or duplicates"
            )
    if "settings_ack" in h2 and not isinstance(h2["settings_ack"], bool):
        raise ProbeError("settings_ack must be boolean")
    for priority in [h2["header_priority"]] if h2.get("header_priority") is not None else []:
        validate_priority(priority)
    if h2.get("priority_frames") is not None:
        frames = h2["priority_frames"]
        if not isinstance(frames, list) or len(frames) > 64:
            raise ProbeError("invalid priority_frames")
        for frame in frames:
            if not isinstance(frame, dict) or set(frame) != {"streamID", "priorityParam"}:
                raise ProbeError("priority_frames need streamID and priorityParam")
            number(frame["streamID"], 1, 2**31 - 1, "streamID", integer=True)
            validate_priority(frame["priorityParam"])
    return value


def validate_priority(value):
    if not isinstance(value, dict) or set(value) != {"weight", "streamDep", "exclusive"}:
        raise ProbeError("priority needs weight, streamDep and exclusive")
    number(value["weight"], 1, 256, "weight", integer=True)
    number(value["streamDep"], 0, 2**31 - 1, "streamDep", integer=True)
    if not isinstance(value["exclusive"], bool):
        raise ProbeError("priority exclusive must be boolean")


def prepare(spec):
    if sys.platform != "linux":
        raise ProbeError(
            "the requests-go helper enforces its CA bundle on Linux; use a local or SSH Linux container"
        )
    if (
        not isinstance(spec, dict)
        or set(spec) - ALLOWED
        or spec.get("backend", "requests-go") != "requests-go"
    ):
        raise ProbeError("unsupported requests-go request fields")
    parts = validate_url(spec.get("url"))
    method = spec.get("method", "GET")
    if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z]{1,16}", method):
        raise ProbeError("invalid HTTP method")
    version = spec.get("http_version", "v2")
    if version not in {"v1", "v1.1", "v2", "v2tls"}:
        raise ProbeError("requests-go supports HTTP/1.1 and HTTP/2; use curl_cffi for HTTP/3")
    timeout = number(
        spec.get("timeout", 30), 1, 120, "requests-go timeout (whole seconds)", integer=True
    )
    limit = number(
        spec.get("max_body_bytes", 8 * 1024 * 1024),
        1,
        64 * 1024 * 1024,
        "max_body_bytes",
        integer=True,
    )
    redirects = number(spec.get("max_redirects", 5), 0, 20, "max_redirects", integer=True)
    if not isinstance(spec.get("allow_redirects", False), bool):
        raise ProbeError("allow_redirects must be boolean")
    headers = spec.get("headers", {})
    items = list(headers.items()) if isinstance(headers, dict) else headers
    if not isinstance(items, list):
        raise ProbeError("headers must be an object or an ordered list of pairs")
    seen, headers = set(), {}
    for pair in items:
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(isinstance(x, str) for x in pair)
        ):
            raise ProbeError("invalid header pair")
        name, value = pair
        if (
            not HEADER.fullmatch(name)
            or any(c in value for c in "\r\n\x00")
            or name.lower() in seen
        ):
            raise ProbeError(
                "invalid or duplicate header; requests-go's request map cannot preserve duplicate names"
            )
        headers[name] = value
        seen.add(name.lower())
    bodies = [key for key in ("json", "data", "data_base64") if key in spec]
    if len(bodies) > 1:
        raise ProbeError("choose one request body representation")
    body = b""
    if "json" in spec:
        body = json.dumps(
            spec["json"], ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        if "content-type" not in seen:
            headers["Content-Type"] = "application/json"
    elif "data" in spec:
        if not isinstance(spec["data"], str):
            raise ProbeError("data must be a string; use data_base64 for bytes")
        body = spec["data"].encode()
    elif "data_base64" in spec:
        try:
            body = base64.b64decode(spec["data_base64"], validate=True)
        except (ValueError, TypeError):
            raise ProbeError("invalid base64 body") from None
    if "user-agent" not in seen:
        headers["User-Agent"] = "BrowserWorkbench/requests-go-" + (expected_version() or "unknown")
    if "accept-encoding" not in seen:
        headers["Accept-Encoding"] = "identity"
    route = spec.get("route", "direct")
    if route not in {"direct", "proxy", "capture"} or route != "proxy" and "proxy" in spec:
        raise ProbeError("use direct, explicit proxy, or capture route")
    proxy = (
        spec.get("proxy", "") if route == "proxy" else CAPTURE_PROXY if route == "capture" else ""
    )
    if route == "proxy" and (
        not isinstance(proxy, str)
        or urlsplit(proxy).scheme not in {"http", "https", "socks5", "socks5h"}
        or not urlsplit(proxy).hostname
    ):
        raise ProbeError("proxy requires an HTTP(S) or SOCKS5 URL")
    import certifi

    ca = spec.get("verify", CAPTURE_CA if route == "capture" else certifi.where())
    if ca is True:
        ca = CAPTURE_CA if route == "capture" else certifi.where()
    if not isinstance(ca, (bool, str)) or isinstance(ca, str) and not Path(ca).is_file():
        raise ProbeError("verify must be boolean or an existing CA bundle on the execution host")
    config_overrides(spec.get("tls_config", {}))
    if "fingerprint_snapshot" in spec and not isinstance(spec["fingerprint_snapshot"], dict):
        raise ProbeError(
            "fingerprint_snapshot must contain the peet.ws JSON object, not a path or a JA4 hash"
        )
    profile = spec.get("impersonate", None if "fingerprint_snapshot" in spec else "chrome")
    if profile is not None and not isinstance(profile, str):
        raise ProbeError("impersonate must be a bundled profile name or null")
    return {
        "url": spec["url"],
        "parts": parts,
        "method": method.upper(),
        "headers": headers,
        "body": body,
        "version": version,
        "timeout": timeout,
        "limit": limit,
        "max_redirects": redirects,
        "proxy": proxy,
        "route": route,
        "ca": ca,
        "profile": profile,
    }


def worker_env():
    blocked = {
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "ssl_cert_file",
        "ssl_cert_dir",
        "requests_ca_bundle",
        "curl_ca_bundle",
        "requestgo_deppath",
        "pythonpath",
        "pythonhome",
        "godebug",
    }
    return {k: v for k, v in os.environ.items() if k.lower() not in blocked}


def call_worker(payload, timeout):
    try:
        ca_context = (
            tempfile.TemporaryDirectory(prefix="bw-go-ca-")
            if payload.get("action") == "request"
            else contextlib.nullcontext(None)
        )
        with ca_context as empty_ca_dir:
            env = worker_env()
            if empty_ca_dir is not None:
                env["SSL_CERT_DIR"] = empty_ca_dir
            if payload.get("action") == "request":
                ca = prepare(payload["spec"])["ca"]
                if isinstance(ca, str):
                    env["SSL_CERT_FILE"] = str(Path(ca).absolute())
            # A Go shared runtime snapshots its environment at process startup;
            # setting os.environ after dlopen is insufficient for its CA cache.
            result = subprocess.run(
                [sys.executable, "-I", "-m", "browser_workbench.go_probe"],
                input=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "backend": "requests-go",
            "error": {"type": "Timeout", "message": "native request deadline exceeded"},
        }
    try:
        report = json.loads(result.stdout)
        if not isinstance(report, dict):
            raise ValueError()
        return report
    except ValueError:
        return {
            "ok": False,
            "backend": "requests-go",
            "error": {
                "type": "NativeError",
                "message": "requests-go helper unavailable or native process failed",
            },
        }


def profiles():
    return call_worker({"action": "profiles"}, 20)


def request(spec, output):
    options = prepare(spec)
    output = Path(output).expanduser().absolute()
    if output.exists():
        raise FileExistsError("output already exists")
    report = call_worker(
        {"action": "request", "spec": spec, "output": str(output)}, options["timeout"] + 5
    )
    if report.get("error", {}).get("type") == "ConfigurationError":
        raise ProbeError(report["error"]["message"])
    if not report.get("ok") and output.is_dir():
        report.setdefault("output_dir", str(output))
        if not (output / "error.json").exists():
            write_private(output / "error.json", (json.dumps(report, indent=2) + "\n").encode())
    return report


def load_library():
    expected = expected_version()
    if expected is None or importlib.metadata.version("requests-go") != expected:
        raise ProbeError("requests-go version mismatch; install the pinned http-go extra")
    # requests-go auto-imports an unrelated top-level paid tls_config package.
    # This helper deliberately selects only its bundled, versioned public data.
    sys.modules["tls_config"] = None
    from requests_go.tls_config import config

    targets = {
        name: value
        for name, value in vars(config).items()
        if name.startswith("TLS_") and isinstance(value, config.TLSConfig)
    }
    return config, targets, {"source": "upstream-release-package", "protocol_reporting": False}


def catalog(targets, native):
    return {
        "ok": True,
        "backend": "requests-go",
        "edition": "community",
        "requests_go_version": expected_version(),
        "native": native,
        "source": "bundled-public-profiles",
        "automatic_updates": False,
        "aliases": ALIASES,
        "http_versions": ["v1.1", "v2"],
        "browser_headers_included": False,
        "profiles": [
            {"target_name": name, "canonical_name": value.name} for name, value in targets.items()
        ],
    }


def fingerprint(spec, options, config, targets):
    if "fingerprint_snapshot" in spec:
        from requests_go.tls_config.convert_config import to_tls_config

        try:
            selected = to_tls_config(spec["fingerprint_snapshot"]).toJSON()
        except Exception:
            raise ProbeError("invalid or incomplete peet.ws fingerprint snapshot") from None
        selected = {k: v for k, v in selected.items() if k in CONFIG_KEYS}
    else:
        selected = config.TLSConfig().toJSON()
    requested = options["profile"]
    name = ALIASES.get(requested, requested)
    if name is not None:
        if name not in targets:
            raise ProbeError("profile is not bundled; use http profiles --backend requests-go")
        selected.update(copy.deepcopy(targets[name].toJSON()))
    for key, value in spec.get("tls_config", {}).items():
        if key in {"tls_extensions", "http2_settings"}:
            selected[key] = {**selected.get(key, {}), **value}
        else:
            selected[key] = value
    selected.pop("id", None)
    # Some upstream presets include nullable fields; validate explicitly supplied
    # overrides separately, and never let a snapshot provide a native session ID.
    selected["force_http1"] = options["version"] in {"v1", "v1.1"}
    # The Go transport still indexes JA3 fields before applying raw ClientHello.
    # Never let an empty/default 'None' string reach that native code path.
    checked = {k: v for k, v in selected.items() if k in CONFIG_KEYS and v is not None}
    for key in ("tls_extensions", "http2_settings"):
        if key in checked:
            checked[key] = {k: v for k, v in checked[key].items() if v is not None}
    config_overrides(checked)
    if not selected.get("ja3") or selected["ja3"] == "None":
        raise ProbeError(
            "select a base TLS profile or supply a valid JA3, including when using ClientHello hex"
        )
    result = config.TLSConfig().fromJSON(selected)
    result.id = uuid.uuid4().hex
    return result, name, {k: v for k, v in result.toJSON().items() if k != "id"}


def run_request(spec, output, options, config, targets, native):
    from requests_go.tls_client.stream import open_stream
    from requests_go.tls_client.client import freeSession
    from urllib3.response import HTTPResponse
    from urllib3._collections import HTTPHeaderDict

    fp, name, config_record = fingerprint(spec, options, config, targets)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    result = {
        "backend": "requests-go",
        "edition": "community",
        "requests_go_version": expected_version(),
        "profile_requested": options["profile"],
        "profile_resolved": name,
        "custom_fingerprint": bool(spec.get("tls_config") or "fingerprint_snapshot" in spec),
        "requested_http_version": options["version"],
        "method": options["method"],
        "origin": f"{options['parts'].scheme}://{options['parts'].netloc}",
        "route": options["route"],
        "tls_verification": options["ca"] is not False,
        "fingerprint_verified": False,
        "response_header_order_preserved": False,
        "cookie_policy": "explicit-headers-only",
        "origin_tls_fingerprint": (
            "not-applicable-http"
            if options["parts"].scheme == "http"
            else {
                "direct": "requests-go",
                "capture": "mitmproxy",
                "proxy": "depends-on-proxy-interception",
            }[options["route"]]
        ),
        "output_dir": str(output),
        "native_source": native["source"],
        "redirect_count": 0,
    }
    params = {
        "Id": fp.id,
        "Method": options["method"],
        "Url": options["url"],
        "Headers": options["headers"],
        "Body": base64.b64encode(options["body"]).decode(),
        "Timeout": options["timeout"],
        "AllowRedirects": False,
        "Proxies": options["proxy"],
        "Verify": options["ca"] is not False,
        "Ja3": str(fp.ja3) if fp.ja3 is not None else "",
        "RandomJA3": fp.random_ja3,
        "ForceHTTP1": fp.force_http1,
        "HeadersOrder": fp.headers_order or list(options["headers"]),
        "UnChangedHeaderKey": fp.un_changed_header_key,
        "PseudoHeaderOrder": fp.pseudo_header_order,
        "TLSExtensions": json.dumps(fp.tls_extensions.toMap()),
        "HTTP2Settings": json.dumps(fp.http2_settings.toMap()),
    }
    body_stream = None
    session_ids = set()
    try:
        for step in range(options["max_redirects"] + 1):
            # Upstream's transport cache key omits URL scheme. A new native
            # session per hop keeps HTTP -> HTTPS redirects on the chosen TLS
            # configuration instead of reusing a plain-HTTP transport.
            params["Id"] = uuid.uuid4().hex
            session_ids.add(params["Id"])
            meta, body_stream = open_stream(params)
            headers = HTTPHeaderDict()
            for key, values in meta.get("headers", {}).items():
                for value in values:
                    headers.add(key, value)
            status = meta["status_code"]
            location = headers.get("location")
            if not (
                spec.get("allow_redirects", False)
                and status in {301, 302, 303, 307, 308}
                and location
            ):
                break
            body_stream.close()
            if step == options["max_redirects"]:
                raise ProbeError("redirect limit exceeded")
            next_url = urljoin(params["Url"], location)
            old, new = validate_url(params["Url"]), validate_url(next_url)
            if (old.scheme, old.hostname, old.port or (443 if old.scheme == "https" else 80)) != (
                new.scheme,
                new.hostname,
                new.port or (443 if new.scheme == "https" else 80),
            ):
                params["Headers"] = {
                    k: v
                    for k, v in params["Headers"].items()
                    if k.lower() not in {"authorization", "proxy-authorization", "cookie", "host"}
                }
            if (
                status == 303
                and params["Method"] != "HEAD"
                or status in {301, 302}
                and params["Method"] == "POST"
            ):
                params.update(Method="GET", Body="")
                params["Headers"] = {
                    k: v
                    for k, v in params["Headers"].items()
                    if k.lower() not in {"content-type", "content-length"}
                }
            params["Url"] = next_url
            result["redirect_count"] += 1
        decoded = HTTPResponse(
            body=body_stream, headers=headers, preload_content=False, decode_content=True
        )
        checksum, count, truncated = hashlib.sha256(), 0, False
        with os.fdopen(
            os.open(output / "body.partial", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as stream:
            while True:
                chunk = decoded.read(min(65536, options["limit"] - count + 1))
                if not chunk:
                    break
                part = chunk[: options["limit"] - count]
                stream.write(part)
                checksum.update(part)
                count += len(part)
                if len(part) != len(chunk):
                    truncated = True
                    break
        protocol = {"HTTP/1.0": "V1_0", "HTTP/1.1": "V1_1", "HTTP/2.0": "V2_0"}.get(
            meta.get("protocol")
        )
        result.update(
            ok=True,
            status_code=status,
            http_success=200 <= status < 400,
            actual_http_version=protocol,
            protocol_reported=protocol is not None,
            body_bytes=count,
            body_sha256=checksum.hexdigest(),
            body_truncated=truncated,
            body_decoded=True,
        )
        details = {
            **result,
            "url": meta["url"],
            "headers": list(headers.iteritems()),
            "fingerprint_options": config_record,
            "native": native,
        }
        write_private(
            output / "response.json",
            (json.dumps(details, ensure_ascii=False, indent=2) + "\n").encode(),
        )
        (output / "body.partial").rename(output / "body.bin")
    except Exception as exc:
        error_type = type(exc).__name__
        detail = str(exc).lower()
        if "x509:" in detail or "certificate" in detail:
            error_type = "TLSVerificationError"
        elif "timeout" in detail or "deadline" in detail:
            error_type = "Timeout"
        result.update(
            ok=False,
            error={
                "type": error_type,
                "message": "request failed; check CA, route, protocol and TLS configuration",
            },
        )
        write_private(
            output / "error.json",
            (json.dumps({**result, "native_error": str(exc)}, indent=2) + "\n").encode(),
        )
    finally:
        if body_stream is not None:
            body_stream.close()
        for session_id in session_ids:
            freeSession(session_id.encode())
    return result


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_SPEC + 8192)
        if len(raw) >= MAX_SPEC + 8192:
            raise ProbeError("request specification too large")
        payload = json.loads(raw)
        options = prepare(payload["spec"]) if payload.get("action") == "request" else None
        config, targets, native = load_library()
        if payload.get("action") == "profiles":
            result = catalog(targets, native)
        elif options:
            result = run_request(
                payload["spec"], payload["output"], options, config, targets, native
            )
        else:
            raise ProbeError("unknown requests-go action")
    except ProbeError as exc:
        result = {
            "ok": False,
            "backend": "requests-go",
            "error": {"type": "ConfigurationError", "message": str(exc)},
        }
    except Exception:
        result = {
            "ok": False,
            "backend": "requests-go",
            "error": {
                "type": "DependencyError",
                "message": "requests-go unavailable or input invalid; install the pinned http-go extra",
            },
        }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
