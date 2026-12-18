"""Per-platform OAuth flows: YouTube (Google), Meta (Facebook Login -> Page token) and TikTok.

All three use the same `run_authorization` helper, so every platform supports both the
loopback listener and the headless copy-paste redirect-URL flow.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import httpx

from ..config import UploaderConfig
from ..errors import AuthError, ConfigurationError
from .oauth import AuthURL, build_auth_url, form_post, json_get, new_state, pkce_pair, run_authorization
from .store import TokenSet, token_store_platform

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
META_DIALOG_URL = "https://www.facebook.com/{version}/dialog/oauth"
META_GRAPH_BASE = "https://graph.facebook.com/{version}"
TIKTOK_AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"

DEFAULT_YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
DEFAULT_TIKTOK_SCOPES = ["video.publish", "user.info.basic"]


@dataclass
class AuthBundle:
    store_platform: str
    auth: AuthURL
    exchange: Callable[[str], TokenSet]
    refresh: Callable[[TokenSet], TokenSet]
    code_verifier: str | None = None


def _clock(clock: Callable[[], float] | None) -> Callable[[], float]:
    return clock or time.time


def _require(value: str, what: str) -> str:
    if not value:
        raise ConfigurationError(f"{what} is not configured (set it in uploader.yaml or the matching FLOW_UPLOAD_* env var)")
    return value


# --------------------------------------------------------------------------- YouTube


def youtube_bundle(cfg: UploaderConfig, profile: str, *, client: httpx.Client, clock: Callable[[], float] | None = None) -> AuthBundle:
    clock = _clock(clock)
    client_id = _require(cfg.youtube.client_id, "youtube.client_id / FLOW_UPLOAD_YT_CLIENT_ID")
    _require(cfg.youtube.client_secret, "youtube.client_secret / FLOW_UPLOAD_YT_CLIENT_SECRET")
    verifier, challenge = pkce_pair()
    state = new_state()
    redirect_uri = cfg.youtube.redirect_uri
    url = build_auth_url(
        GOOGLE_AUTHORIZE_URL,
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(cfg.youtube.scopes or DEFAULT_YOUTUBE_SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        },
    )

    def exchange(code: str) -> TokenSet:
        body = form_post(
            client,
            GOOGLE_TOKEN_URL,
            {
                "code": code,
                "client_id": client_id,
                "client_secret": cfg.youtube.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
            platform="youtube",
        )
        return _youtube_tokens(body, cfg, profile, clock())

    def refresh(tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise AuthError("youtube: no refresh token stored — re-run `flow-upload auth youtube`")
        body = form_post(
            client,
            GOOGLE_TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh_token,
                "client_id": client_id,
                "client_secret": cfg.youtube.client_secret,
            },
            platform="youtube",
        )
        new = _youtube_tokens(body, cfg, profile, clock())
        if not new.refresh_token:
            new.refresh_token = tokens.refresh_token
        return new

    return AuthBundle("youtube", AuthURL(url=url, state=state, redirect_uri=redirect_uri, extra={}), exchange, refresh, verifier)


def _youtube_tokens(body: Mapping[str, Any], cfg: UploaderConfig, profile: str, now: float) -> TokenSet:
    access = str(body.get("access_token") or "")
    if not access:
        raise AuthError("youtube: token response contained no access_token", raw=str(body)[:500])
    expires_in = body.get("expires_in")
    return TokenSet(
        platform="youtube",
        profile=profile,
        access_token=access,
        refresh_token=str(body.get("refresh_token") or ""),
        token_type=str(body.get("token_type") or "Bearer"),
        expires_at=(now + float(expires_in) if expires_in is not None else None),
        scopes=str(body.get("scope") or " ".join(cfg.youtube.scopes or DEFAULT_YOUTUBE_SCOPES)).split(),
        extra={"id_token_present": bool(body.get("id_token"))},
    )


# --------------------------------------------------------------------------- Meta (Facebook Login)


def meta_bundle(cfg: UploaderConfig, profile: str, *, client: httpx.Client, clock: Callable[[], float] | None = None) -> AuthBundle:
    clock = _clock(clock)
    app_id = _require(cfg.meta.app_id, "meta.app_id / FLOW_UPLOAD_META_APP_ID")
    _require(cfg.meta.app_secret, "meta.app_secret / FLOW_UPLOAD_META_APP_SECRET")
    ver = cfg.meta.graph_version
    redirect_uri = cfg.meta.redirect_uri
    state = new_state()
    url = build_auth_url(
        META_DIALOG_URL.format(version=ver),
        {
            "client_id": app_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "response_type": "code",
            "scope": ",".join(cfg.meta.permissions),
        },
    )
    base = META_GRAPH_BASE.format(version=ver)

    def exchange(code: str) -> TokenSet:
        body = json_get(
            client,
            f"{base}/oauth/access_token",
            {
                "client_id": app_id,
                "redirect_uri": redirect_uri,
                "client_secret": cfg.meta.app_secret,
                "code": code,
            },
            platform="meta",
        )
        short_token = str(body.get("access_token") or "")
        if not short_token:
            raise AuthError("meta: no access_token in code exchange response", raw=str(body)[:500])
        return _meta_exchange_long_lived(short_token)

    def _meta_exchange_long_lived(short_token: str) -> TokenSet:
        long_body = json_get(
            client,
            f"{base}/oauth/access_token",
            {
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": cfg.meta.app_secret,
                "fb_exchange_token": short_token,
            },
            platform="meta",
        )
        user_token = str(long_body.get("access_token") or short_token)
        expires_in = long_body.get("expires_in")
        return _meta_page_tokens(user_token, expires_in, profile, cfg, client, clock())

    def refresh(tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise AuthError("meta: no long-lived user token stored — re-run `flow-upload auth facebook`")
        return _meta_exchange_long_lived(tokens.refresh_token)

    return AuthBundle("meta", AuthURL(url=url, state=state, redirect_uri=redirect_uri, extra={"graph_version": ver}), exchange, refresh)


def _meta_page_tokens(user_token: str, expires_in: Any, profile: str, cfg: UploaderConfig, client: httpx.Client, now: float) -> TokenSet:
    ver = cfg.meta.graph_version
    base = META_GRAPH_BASE.format(version=ver)
    accounts = json_get(client, f"{base}/me/accounts", {"access_token": user_token, "fields": "id,name,access_token"}, platform="meta")
    pages = [p for p in (accounts.get("data") or []) if isinstance(p, dict) and p.get("id")]
    if not pages:
        raise AuthError(
            "meta: this Facebook user manages no Page — Facebook Reels/Instagram publishing needs a Page with CREATE_CONTENT",
        )
    wanted = str(cfg.profile_settings("facebook", profile).get("page_id") or "").strip()
    page = next((p for p in pages if str(p.get("id")) == wanted), None) if wanted else pages[0]
    if page is None:
        raise AuthError(f"meta: configured page_id {wanted!r} is not among the user's pages ({[p['id'] for p in pages]})")
    page_token = str(page.get("access_token") or "")
    if not page_token:
        raise AuthError("meta: /me/accounts returned no page access_token (missing pages_manage_posts / page role?)")
    ig_user_id = None
    try:
        ig = json_get(client, f"{base}/{page['id']}", {"fields": "instagram_business_account", "access_token": page_token}, platform="meta")
        ig_user_id = (ig.get("instagram_business_account") or {}).get("id")
    except AuthError:
        ig_user_id = None
    expires_at = (now + float(expires_in)) if expires_in else None
    return TokenSet(
        platform="meta",
        profile=profile,
        access_token=page_token,           # page access token (used for FB Reels + IG Reels)
        refresh_token=user_token,          # long-lived user token (used to refresh the page token)
        token_type="Bearer",
        expires_at=expires_at,
        scopes=list(cfg.meta.permissions),
        extra={"page_id": str(page["id"]), "page_name": page.get("name"), "ig_user_id": str(ig_user_id) if ig_user_id else None, "graph_version": ver},
    )


# --------------------------------------------------------------------------- TikTok


def tiktok_bundle(cfg: UploaderConfig, profile: str, *, client: httpx.Client, clock: Callable[[], float] | None = None) -> AuthBundle:
    clock = _clock(clock)
    client_key = _require(cfg.tiktok.client_key, "tiktok.client_key / FLOW_UPLOAD_TIKTOK_CLIENT_KEY")
    _require(cfg.tiktok.client_secret, "tiktok.client_secret / FLOW_UPLOAD_TIKTOK_CLIENT_SECRET")
    verifier, challenge = pkce_pair()
    state = new_state()
    redirect_uri = cfg.tiktok.redirect_uri
    url = build_auth_url(
        TIKTOK_AUTHORIZE_URL,
        {
            "client_key": client_key,
            "scope": ",".join(cfg.tiktok.scopes or DEFAULT_TIKTOK_SCOPES),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )

    def exchange(code: str) -> TokenSet:
        body = form_post(
            client,
            TIKTOK_TOKEN_URL,
            {
                "client_key": client_key,
                "client_secret": cfg.tiktok.client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
            platform="tiktok",
        )
        return _tiktok_tokens(body, cfg, profile, clock())

    def refresh(tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise AuthError("tiktok: no refresh token stored — re-run `flow-upload auth tiktok`")
        body = form_post(
            client,
            TIKTOK_TOKEN_URL,
            {
                "client_key": client_key,
                "client_secret": cfg.tiktok.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh_token,
            },
            platform="tiktok",
        )
        new = _tiktok_tokens(body, cfg, profile, clock())
        if not new.refresh_token:
            new.refresh_token = tokens.refresh_token
        if not new.extra.get("open_id") and tokens.extra.get("open_id"):
            new.extra["open_id"] = tokens.extra["open_id"]
        return new

    return AuthBundle("tiktok", AuthURL(url=url, state=state, redirect_uri=redirect_uri, extra={}), exchange, refresh, verifier)


def _tiktok_tokens(body: Mapping[str, Any], cfg: UploaderConfig, profile: str, now: float) -> TokenSet:
    err = body.get("error")
    if err and str(err).lower() not in ("ok", "none", "0"):
        raise AuthError(f"tiktok: token error {err}: {body.get('error_description') or ''}", raw=str(body)[:500])
    access = str(body.get("access_token") or "")
    if not access:
        raise AuthError("tiktok: token response contained no access_token", raw=str(body)[:500])
    expires_in = body.get("expires_in")
    return TokenSet(
        platform="tiktok",
        profile=profile,
        access_token=access,
        refresh_token=str(body.get("refresh_token") or ""),
        token_type=str(body.get("token_type") or "Bearer"),
        expires_at=(now + float(expires_in) if expires_in is not None else None),
        scopes=str(body.get("scope") or ",".join(cfg.tiktok.scopes or DEFAULT_TIKTOK_SCOPES)).replace(",", " ").split(),
        extra={"open_id": body.get("open_id"), "refresh_expires_in": body.get("refresh_expires_in")},
    )


# --------------------------------------------------------------------------- dispatch


def bundle_for(platform: str, cfg: UploaderConfig, profile: str, *, client: httpx.Client, clock: Callable[[], float] | None = None) -> AuthBundle:
    sp = token_store_platform(platform)
    if sp == "youtube":
        return youtube_bundle(cfg, profile, client=client, clock=clock)
    if sp == "meta":
        return meta_bundle(cfg, profile, client=client, clock=clock)
    if sp == "tiktok":
        return tiktok_bundle(cfg, profile, client=client, clock=clock)
    raise ConfigurationError(f"no OAuth flow for platform {platform!r}")


def authenticate(
    platform: str,
    cfg: UploaderConfig,
    profile: str | None = None,
    *,
    manual: bool | None = None,
    redirect_url: str | None = None,
    stdin: Callable[[str], str] = input,
    stdout: Callable[[str], None] | None = None,
    env: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
    clock: Callable[[], float] | None = None,
    open_browser: bool = True,
    timeout: float = 300.0,
) -> TokenSet:
    """Run the full auth flow for one platform profile and return the TokenSet."""
    profile_name = cfg.resolve_profile("facebook" if token_store_platform(platform) == "meta" else platform, profile)
    owned = client is None
    if owned:
        client = httpx.Client(timeout=60.0)
    try:
        bundle = bundle_for(platform, cfg, profile_name, client=client, clock=clock)
        return run_authorization(
            auth_url=bundle.auth.url,
            state=bundle.auth.state,
            redirect_uri=bundle.auth.redirect_uri,
            exchange=bundle.exchange,
            manual=manual,
            redirect_url=redirect_url,
            stdin=stdin,
            stdout=stdout,
            env=env,
            timeout=timeout,
            open_browser=open_browser,
        )
    finally:
        if owned:
            client.close()


def refresh_tokens(platform: str, tokens: TokenSet, cfg: UploaderConfig, *, client: httpx.Client, clock: Callable[[], float] | None = None) -> TokenSet:
    """Refresh an expired access token using the stored refresh token / long-lived token."""
    profile = tokens.profile
    sp = token_store_platform(platform)
    bundle = bundle_for(sp, cfg, profile, client=client, clock=clock)
    return bundle.refresh(tokens)
