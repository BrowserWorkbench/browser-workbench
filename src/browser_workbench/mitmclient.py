"""mitmweb transport, independent of CLI parsing and session management."""

from __future__ import annotations
import io as stdlib_io
import base64
import os
import urllib.parse
from typing import Any, Self
import httpx
from mitmproxy import io as mitm_io
from mitmproxy.flow import Flow


class MitmctlError(RuntimeError):
    pass


class MitmwebClient:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        token = os.environ.get("MITMPROXY_WEB_PASSWORD", "")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            follow_redirects=True,
            trust_env=False,
            headers=self.headers,
        )

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            kwargs.setdefault("headers", {}).update(self.xsrf_headers())
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise MitmctlError(f"cannot reach mitmweb at {self.base_url}: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text.strip()
            if len(detail) > 500:
                detail = detail[:500] + "…"
            raise MitmctlError(
                f"mitmweb {method.upper()} {path} returned {response.status_code}"
                + (f": {detail}" if detail else "")
            )
        return response

    def xsrf_headers(self) -> dict[str, str]:
        token = self.http.cookies.get("_mitmproxy_xsrf")
        if not token:
            try:
                self.http.get("/updates")
            except httpx.HTTPError as exc:
                raise MitmctlError(f"cannot initialize mitmweb session: {exc}") from exc
            token = self.http.cookies.get("_mitmproxy_xsrf")
        if not token:
            raise MitmctlError("mitmweb did not issue an XSRF token")
        return {"X-XSRFToken": token}

    def state(self) -> dict[str, Any]:
        return self.request("GET", "/state.json").json()

    def options(self) -> dict[str, dict[str, Any]]:
        return self.request("GET", "/options.json").json()

    def set_options(self, values: dict[str, Any]) -> None:
        self.request("PUT", "/options", json=values)

    def events(self) -> list[dict[str, Any]]:
        return self.request("GET", "/events.json").json()

    def metadata(self) -> list[dict[str, Any]]:
        from mitmproxy.tools.web.app import flow_to_json

        return [flow_to_json(flow) for flow in self.parsed_flows()]

    def dump(self, expression: str | None = None) -> bytes:
        commands = self.request("GET", "/commands").json()
        if "workbench.dump" in commands:
            result = self.request(
                "POST", "/commands/workbench.dump", json={"arguments": [expression or "~all"]}
            ).json()
            if "error" in result:
                raise MitmctlError(str(result["error"]))
            return base64.b64decode(result["value"], validate=True)
        if (self.options().get("view_filter") or {}).get("value"):
            raise MitmctlError(
                "legacy mitmweb has an active UI filter; load workbench addon for independent queries"
            )
        params = {"filter": expression} if expression else None
        return self.request("GET", "/flows/dump", params=params).content

    def parsed_flows(self, expression: str | None = None) -> list[Flow]:
        data = self.dump(expression)
        try:
            return list(mitm_io.FlowReader(stdlib_io.BytesIO(data)).stream())
        except Exception as exc:
            raise MitmctlError(f"cannot parse mitmweb flow dump: {exc}") from exc

    def resolve(self, flow_id: str) -> dict[str, Any]:
        matches = [flow for flow in self.metadata() if str(flow.get("id", "")).startswith(flow_id)]
        if not matches:
            raise MitmctlError(f"flow not found: {flow_id}")
        if len(matches) > 1:
            ids = ", ".join(str(flow.get("id")) for flow in matches[:8])
            raise MitmctlError(f"ambiguous flow id {flow_id}: {ids}")
        return matches[0]

    def content(
        self,
        flow_id: str,
        message: str,
        *,
        raw: bool = False,
        view: str = "auto",
        lines: int | None = None,
    ) -> bytes | dict[str, Any] | list[dict[str, Any]]:
        flow_id = str(self.resolve(flow_id)["id"])
        if raw:
            return self.request("GET", f"/flows/{flow_id}/{message}/content.data").content
        params = {"lines": lines} if lines else None
        return self.request(
            "GET",
            f"/flows/{flow_id}/{message}/content/{urllib.parse.quote(view, safe='')}.json",
            params=params,
        ).json()

    def update_flow(self, flow_id: str, values: dict[str, Any]) -> None:
        flow = self.resolve(flow_id)
        self.request("PUT", f"/flows/{flow['id']}", json=values)

    def action(self, flow_id: str, action: str) -> str:
        flow = self.resolve(flow_id)
        response = self.request("POST", f"/flows/{flow['id']}/{action}")
        return response.text.strip()

    def delete(self, flow_id: str) -> None:
        flow = self.resolve(flow_id)
        self.request("DELETE", f"/flows/{flow['id']}")

    def clear(self) -> None:
        self.request("POST", "/clear")
