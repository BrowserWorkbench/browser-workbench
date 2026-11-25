# /// script
# requires-python = ">=3.11,<3.15"
# dependencies = ["iv8==0.1.4"]
# ///
"""Execute local JavaScript in iv8 with an outer process timeout and JSON results."""

import argparse
import importlib.metadata
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path else None


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--script",
        type=Path,
        action="append",
        default=[],
        help="JS file; repeat in execution order",
    )
    parser.add_argument("--eval", help="JS source to evaluate after the script files")
    parser.add_argument(
        "--snapshot", type=Path, help="page.load JSON: baseURL, html, optional resources/headers"
    )
    parser.add_argument("--environment", type=Path, help="JSON browser environment overrides")
    parser.add_argument("--config", type=Path, help="JSON iv8 runtime configuration")
    parser.add_argument(
        "--result", help="JSON-compatible JS expression evaluated after event-loop processing"
    )
    parser.add_argument(
        "--advance-ms",
        type=float,
        help="Explicitly advance the event loop by this many milliseconds",
    )
    parser.add_argument("--drain", action="store_true", help="Drain currently due event-loop work")
    parser.add_argument(
        "--netlog",
        action="store_true",
        help="Include simulated request records; these do not prove real network traffic",
    )
    parser.add_argument("--time-mode", choices=["logical", "system"], default="logical")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable API monitoring without opening a DevTools listener",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20,
        help="Worker wall-clock limit in seconds; excludes uv dependency setup",
    )
    parser.add_argument("--output", type=Path, help="Also save the JSON result to this file")
    parser.add_argument("--_worker-output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    if args.advance_ms is not None and (not math.isfinite(args.advance_ms) or args.advance_ms < 0):
        parser.error("--advance-ms must be finite and nonnegative")
    if not (args.script or args.eval is not None or args.snapshot or args.result):
        parser.error("provide --eval, --script, --snapshot or --result")
    return args


def execute(args):
    import iv8

    config = json_file(args.config) or {}
    # Give the explicit CLI time mode precedence over config.time.mode.
    config.setdefault("time", {})["mode"] = args.time_mode
    with iv8.JSContext(
        environment=json_file(args.environment),
        config=config,
        mode="debug" if args.debug else "prod",
        time_mode=args.time_mode,
    ) as ctx:
        result = None
        if args.snapshot:
            snapshot = json_file(args.snapshot)
            if not isinstance(snapshot, dict) or not all(
                isinstance(snapshot.get(k), str) for k in ("baseURL", "html")
            ):
                raise ValueError("snapshot requires string baseURL and html fields")
            ctx.eval("window.__iv8__.page.load(" + json.dumps(snapshot) + ")", name="iv8-snapshot")
        for path in args.script:
            result = ctx.eval(
                path.read_text(encoding="utf-8-sig"), name=str(path.resolve()), to_py=True
            )
        if args.eval is not None:
            result = ctx.eval(args.eval, name="iv8-expression", to_py=True)
        if args.advance_ms is not None:
            ctx.eval(f"window.__iv8__.eventLoop.advance({args.advance_ms!r})")
        if args.drain:
            ctx.eval("window.__iv8__.eventLoop.drain()")
        if args.result is not None:
            result = ctx.eval(args.result, name="iv8-result", to_py=True)
        payload = {
            "ok": True,
            "iv8_version": importlib.metadata.version("iv8"),
            "python_version": sys.version.split()[0],
            "time_mode": args.time_mode,
            "result": result,
        }
        if args.netlog:
            payload["netlog"] = ctx.eval("window.__iv8__.netLog.entries", to_py=True)
        # Serialize while JS-backed objects are still valid. Unsupported values fail explicitly.
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)


def main():
    args = arguments()
    if args._worker_output:
        try:
            text = execute(args)
            code = 0
        except Exception as exc:
            text = json.dumps(
                {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}},
                ensure_ascii=False,
            )
            code = 1
        args._worker_output.write_text(text, encoding="utf-8")
        return code

    with tempfile.TemporaryDirectory(prefix="iv8-run-") as temporary:
        output = Path(temporary) / "result.json"
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            *sys.argv[1:],
            "--_worker-output",
            str(output),
        ]
        try:
            completed = subprocess.run(command, capture_output=True, timeout=args.timeout)
            # Keep native/runtime diagnostics separate from the result JSON.
            sys.stderr.buffer.write(completed.stdout + completed.stderr)
            code = completed.returncode
            text = (
                output.read_text(encoding="utf-8")
                if output.exists()
                else json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "type": "WorkerExit",
                            "message": f"iv8 worker exited with code {code}",
                        },
                    }
                )
            )
            if not output.exists() and code == 0:
                code = 1
        except subprocess.TimeoutExpired:
            code = 124
            text = json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "Timeout",
                        "message": f"iv8 exceeded {args.timeout:g} seconds",
                    },
                }
            )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code if code >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
