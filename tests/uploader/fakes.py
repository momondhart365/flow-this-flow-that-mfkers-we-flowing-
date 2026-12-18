"""Fake HTTP gateway for adapter tests: routes by (method, host, path) on an httpx.MockTransport."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

import httpx


@dataclass
class CapturedRequest:
    method: str
    url: str
    host: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    raw_body: bytes
    json_body: Any = None
    form_body: dict[str, str] | None = None
    files_body: Any = None

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


@dataclass
class FakeGateway:
    """Programmable fake API. Add routes with `route(method, host_suffix, path, handler)`.

    The handler receives the CapturedRequest and returns an httpx.Response (or a
    (status, json_dict) tuple, or a (status, json_dict, headers) tuple).
    """

    routes: list[tuple[str, str, str, Callable[..., Any]]] = field(default_factory=list)
    requests: list[CapturedRequest] = field(default_factory=list)
    default: Callable[[CapturedRequest], Any] | None = None

    def route(self, method: str, host_suffix: str, path: str, handler: Callable[..., Any]) -> "FakeGateway":
        """path may be exact ('/videos') or end with '*' for prefix match ('/video_reels'. '/*' etc.)."""
        self.routes.append((method.upper(), host_suffix, path, handler))
        return self

    def handle(self, request: httpx.Request) -> httpx.Response:
        raw = request.read()
        split = urlsplit(str(request.url))
        query = {k: v[0] for k, v in parse_qs(split.query, keep_blank_values=True).items()}
        headers = {k.lower(): v for k, v in request.headers.items()}
        json_body = None
        form = None
        if raw:
            ctype = headers.get("content-type", "")
            if "json" in ctype:
                try:
                    json_body = json.loads(raw)
                except ValueError:
                    json_body = None
            elif "application/x-www-form-urlencoded" in ctype:
                form = {k: v[0] for k, v in parse_qs(raw.decode(), keep_blank_values=True).items()}
        cap = CapturedRequest(
            method=request.method.upper(),
            url=str(request.url),
            host=split.netloc,
            path=split.path,
            query=query,
            headers=headers,
            raw_body=raw,
            json_body=json_body,
            form_body=form,
        )
        self.requests.append(cap)
        for method, host_suffix, path, handler in self.routes:
            if method != cap.method:
                continue
            if not cap.host.endswith(host_suffix):
                continue
            if path.endswith("*"):
                if not cap.path.startswith(path[:-1]):
                    continue
            elif cap.path != path:
                continue
            out = handler(cap)
            return self._to_response(out)
        if self.default is not None:
            return self._to_response(self.default(cap))
        return httpx.Response(404, json={"error": f"no fake route for {cap.method} {cap.host}{cap.path}"})

    @staticmethod
    def _to_response(out: Any) -> httpx.Response:
        if isinstance(out, httpx.Response):
            return out
        if isinstance(out, tuple):
            if len(out) == 2:
                status, body = out
                headers = None
            else:
                status, body, headers = out
            if isinstance(body, (dict, list)):
                return httpx.Response(status, json=body, headers=headers)
            return httpx.Response(status, content=body or b"", headers=headers)
        if isinstance(out, dict):
            return httpx.Response(200, json=out)
        return httpx.Response(200, content=out or b"")

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport(), timeout=30.0)

    # -- helpers -----------------------------------------------------------
    def requests_for(self, method: str | None = None, host_suffix: str | None = None, path_contains: str | None = None) -> list[CapturedRequest]:
        out = []
        for r in self.requests:
            if method and r.method != method.upper():
                continue
            if host_suffix and not r.host.endswith(host_suffix):
                continue
            if path_contains and path_contains not in r.path:
                continue
            out.append(r)
        return out

    def count(self, method: str | None = None, path_contains: str | None = None, host_suffix: str | None = None) -> int:
        return len(self.requests_for(method, host_suffix, path_contains))


def ok(body: dict[str, Any], status: int = 200, headers: dict[str, str] | None = None):
    return (status, body, headers or {})
