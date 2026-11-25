"""Relay mitmweb's root HTML with the Workbench session's tab title."""

import asyncio
from html import escape
import os

from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest
from tornado.httputil import HTTPHeaders
from tornado.web import Application, RequestHandler


UPSTREAM = "http://127.0.0.1:8081/"
UPSTREAM_TITLE = b"<title>mitmproxy</title>"
DESKTOP_NAME = os.environ.get("WORKBENCH_DESKTOP_NAME", "Browser Workbench")
WORKBENCH_TITLE = f"<title>{escape(DESKTOP_NAME)} - mitmweb</title>".encode()
HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def end_to_end_headers(headers):
    excluded = HOP_HEADERS | {
        name.strip().lower() for name in headers.get("Connection", "").split(",")
    }
    forwarded = HTTPHeaders()
    for name, value in headers.get_all():
        if name.lower() not in excluded:
            forwarded.add(name, value)
    return forwarded


class MitmwebPage(RequestHandler):
    async def get(self):
        headers = end_to_end_headers(self.request.headers)
        headers["Accept-Encoding"] = "identity"
        if self.request.method == "GET":
            # Validate against the rewritten HTML, including for cached upstream pages.
            headers.pop("If-None-Match", None)
            headers.pop("If-Modified-Since", None)
        url = UPSTREAM + ("?" + self.request.query if self.request.query else "")
        request = HTTPRequest(
            url,
            method=self.request.method,
            headers=headers,
            body=self.request.body if self.request.method == "POST" else None,
            follow_redirects=False,
            decompress_response=False,
            request_timeout=10,
        )
        try:
            response = await AsyncHTTPClient().fetch(request, raise_error=False)
        except (HTTPClientError, OSError, ValueError):
            self.send_error(502)
            return

        forwarded = end_to_end_headers(response.headers)
        body = response.body
        if (
            forwarded.get("Content-Type", "").split(";", 1)[0].strip().lower() == "text/html"
            and forwarded.get("Content-Encoding", "identity").lower() == "identity"
            and "Content-Range" not in forwarded
            and UPSTREAM_TITLE in body
        ):
            body = body.replace(UPSTREAM_TITLE, WORKBENCH_TITLE, 1)
            for name in (
                "Content-Length",
                "ETag",
                "Content-MD5",
                "Digest",
                "Content-Digest",
                "Repr-Digest",
            ):
                forwarded.pop(name, None)

        self.set_status(response.code, reason=response.reason)
        for name in forwarded:
            self.clear_header(name)
        for name, value in forwarded.get_all():
            self.add_header(name, value)
        self.finish(body)

    post = get


async def main():
    # The index query can contain the session token, so suppress request logging.
    Application([(r"/", MitmwebPage)], log_function=lambda handler: None).listen(
        8082, address="127.0.0.1"
    )
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
