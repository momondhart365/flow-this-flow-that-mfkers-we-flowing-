"""OAuth 2.0 helpers: PKCE, auth-URL building, loopback listener and the HEADLESS flow.

Both flows are supported for every platform:
  * loopback: a local HTTP listener on `redirect_uri` receives `?code=...&state=...`
    after the user approves in a local browser;
  * headless / manual (copy-paste redirect URL): the CLI prints the auth URL, the user
    opens it in a browser on ANY machine, and after approving pastes the full redirect
    URL (the address bar of the page that failed to load) back into the terminal. The
    `code` is parsed from that URL and exchanged with the same `redirect_uri` — so no
    browser and no listening socket are required on the server.

Headless is chosen automatically when no browser can be opened (no DISPLAY /
WAYLAND_DISPLAY on Linux, or FLOW_UPLOAD_MANUAL=1) unless `--manual`/`--no-browser` is
explicit or a `--redirect-url` is supplied for non-interactive runs.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Mapping

import httpx

from ..errors import AuthError, TransientError
from .store import TokenSet

LOOPBACK_HOST = "127.0.0.1"


def pkce_pair(verifier: str | None = None) -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    v = verifier or secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(v.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return v, challenge


def new_state() -> str:
    return secrets.token_urlsafe(24)


def build_auth_url(base_url: str, params: Mapping[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if v is not None}
    return f"{base_url}?{urllib.parse.urlencode(clean)}"


def browser_available(env: Mapping[str, str] | None = None) -> bool:
    """Heuristic: can a browser be opened on this machine?"""
    env = env if env is not None else os.environ
    if env.get("FLOW_UPLOAD_MANUAL") == "1":
        return False
    if sys.platform.startswith("linux"):
        return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    return True


def parse_redirect_code(pasted: str, *, expected_state: str | None = None) -> str:
    """Extract the authorization `code` from a pasted redirect URL / query / raw code."""
    text = (pasted or "").strip()
    if not text:
        raise AuthError("no redirect URL or code was provided")
    if "code=" in text or text.startswith("http") or text.startswith("?"):
        query = urllib.parse.urlsplit(text).query if text.startswith("http") else text.lstrip("?")
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        if "error" in params:
            desc = (params.get("error_description") or params.get("error") or [""])[0]
            raise AuthError(f"authorization was denied by the provider: {desc}")
        if expected_state is not None:
            got = (params.get("state") or [""])[0]
            if got and got != expected_state:
                raise AuthError("OAuth state mismatch — the pasted redirect URL does not belong to this login attempt")
        code = (params.get("code") or [""])[0]
        if code:
            return code
        raise AuthError("the pasted URL contains no ?code=... parameter")
    # assume the user pasted the bare code
    if expected_state is not None and text.startswith("state="):
        raise AuthError("pasted value looks like state only; paste the full redirect URL")
    return text


class _CallbackServer:
    """One-shot loopback HTTP listener that captures ?code&state on the redirect path."""

    def __init__(self, host: str, port: int, path: str) -> None:
        self.host, self.port, self.path = host, port, path or "/"
        self.result: dict[str, str] = {}
        self.event = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path != outer.path:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"not found")
                    return
                params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                outer.result = {k: v[0] for k, v in params.items()}
                body = b"<html><body><h3>flow-upload: authorization received.</h3><p>You can close this window.</p></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                outer.event.set()

            def log_message(self, *args: Any) -> None:  # silence
                return

        self._httpd = HTTPServer((host, port), Handler)

    def serve_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        return t

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _parse_redirect_uri(uri: str) -> tuple[str, int, str]:
    parts = urllib.parse.urlsplit(uri)
    host = parts.hostname or LOOPBACK_HOST
    port = parts.port or 80
    return host, port, parts.path or "/"


def run_authorization(
    *,
    auth_url: str,
    state: str,
    redirect_uri: str,
    exchange: Callable[[str], TokenSet],
    manual: bool | None = None,
    redirect_url: str | None = None,
    stdin: Callable[[str], str] = input,
    stdout: Callable[[str], None] | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 300.0,
    open_browser: bool = True,
) -> TokenSet:
    """Obtain an authorization code (loopback or headless copy-paste) and exchange it."""
    env = env if env is not None else os.environ
    out = stdout or (lambda msg: print(msg, flush=True))

    # 1) non-interactive: the caller already has the redirect URL / code
    if redirect_url:
        code = parse_redirect_code(redirect_url, expected_state=state)
        return exchange(code)

    use_manual = (not browser_available(env)) if manual is None else bool(manual)
    if use_manual:
        out("Headless / manual OAuth flow — no browser is opened on this machine.")
        out("")
        out("1. Open this URL in a browser on any device (phone, laptop, ...):")
        out("")
        out(auth_url)
        out("")
        out(f"2. Sign in and approve. The browser will be redirected to {redirect_uri}?code=...&state=...")
        out("   The page itself may fail to load (that is expected on a headless server).")
        out("3. Copy the ENTIRE URL from the browser's address bar and paste it below.")
        out("")
        pasted = stdin("Paste the full redirect URL (or just the code): ")
        code = parse_redirect_code(pasted, expected_state=state)
        return exchange(code)

    # 2) loopback listener + local browser
    host, port, path = _parse_redirect_uri(redirect_uri)
    try:
        server = _CallbackServer(host, port, path)
    except OSError as exc:
        raise AuthError(
            f"cannot listen on {host}:{port} for the OAuth redirect ({exc}); "
            "re-run with --manual to use the copy-paste redirect-URL flow",
        ) from exc
    thread = server.serve_in_thread()
    try:
        out(f"Opening the browser for authorization; if nothing opens, visit:\n{auth_url}")
        if open_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:  # noqa: BLE001
                out("Could not launch a browser automatically — open the URL above manually.")
        if not server.event.wait(timeout):
            raise AuthError(
                f"timed out after {timeout:g}s waiting for the OAuth redirect on {redirect_uri}; "
                "re-run with --manual to use the copy-paste redirect-URL flow",
            )
        params = server.result
        if "error" in params:
            raise AuthError(f"authorization denied: {params.get('error_description') or params['error']}")
        if params.get("state") and params["state"] != state:
            raise AuthError("OAuth state mismatch in the loopback redirect")
        code = params.get("code")
        if not code:
            raise AuthError("loopback redirect contained no code parameter")
        return exchange(code)
    finally:
        server.close()
        thread.join(timeout=1.0)


# --------------------------------------------------------------------------- HTTP helpers


def form_post(client: httpx.Client, url: str, data: Mapping[str, str], *, platform: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """POST an x-www-form-urlencoded token request and return JSON, mapping errors to AuthError."""
    try:
        resp = client.post(url, data=dict(data), headers={"Accept": "application/json", **(headers or {})})
    except httpx.HTTPError as exc:
        raise TransientError(f"{platform}: token endpoint unreachable: {exc}") from exc
    if resp.status_code >= 400:
        detail = resp.text[:500]
        try:
            body = resp.json()
            detail = str(body.get("error_description") or body.get("error") or detail)
        except Exception:  # noqa: BLE001
            pass
        raise AuthError(f"{platform}: token request failed (HTTP {resp.status_code}): {detail}", raw=resp.text[:1000])
    try:
        body = resp.json()
    except ValueError as exc:
        raise AuthError(f"{platform}: token endpoint returned non-JSON", raw=resp.text[:500]) from exc
    if not isinstance(body, dict):
        raise AuthError(f"{platform}: unexpected token response", raw=resp.text[:500])
    return body


def json_get(client: httpx.Client, url: str, params: Mapping[str, Any], *, platform: str) -> dict[str, Any]:
    try:
        resp = client.get(url, params={k: v for k, v in params.items() if v is not None})
    except httpx.HTTPError as exc:
        raise TransientError(f"{platform}: request failed: {exc}") from exc
    if resp.status_code >= 400:
        raise AuthError(f"{platform}: HTTP {resp.status_code}: {resp.text[:400]}", raw=resp.text[:1000])
    body = resp.json()
    if not isinstance(body, dict):
        raise AuthError(f"{platform}: unexpected response", raw=resp.text[:500])
    return body


@dataclass
class AuthURL:
    url: str
    state: str
    redirect_uri: str
    extra: dict[str, Any]


def now() -> float:
    return time.time()
