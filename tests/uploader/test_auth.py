import json
import os
import socket
import stat
import threading
import time

import httpx
import pytest

from flow_upload.auth import flows, oauth
from flow_upload.auth.store import TokenSet, TokenStore, token_store_platform
from flow_upload.config import UploaderConfig, config_from_dict
from flow_upload.errors import AuthError, ConfigurationError

from .fakes import FakeGateway
from .conftest import make_token


def auth_cfg(tmp_path):
    return config_from_dict(
        {
            "tokens_dir": str(tmp_path / "tokens"),
            "state_db": str(tmp_path / "q.sqlite"),
            "youtube": {
                "client_id": "yt-client",
                "client_secret": "yt-secret",
                "redirect_uri": "http://127.0.0.1:8765/callback",
            },
            "meta": {
                "app_id": "meta-app",
                "app_secret": "meta-secret",
                "redirect_uri": "http://127.0.0.1:8765/callback",
                "graph_version": "v21.0",
            },
            "tiktok": {
                "client_key": "tt-key",
                "client_secret": "tt-secret",
                "redirect_uri": "http://127.0.0.1:8765/callback",
            },
        }
    )


# --------------------------------------------------------------------------- token store


def test_token_store_perms_atomic_and_roundtrip(tmp_path):
    store = TokenStore(tmp_path / "tokens")
    ts = make_token("youtube", "default", expires_at=time.time() + 3600, scopes=["s1"], extra={"k": "v"})
    path = store.save(ts)
    assert stat.S_IMODE(os.stat(tmp_path / "tokens").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert path.name == "youtube__default.json"
    leftovers = [p for p in (tmp_path / "tokens").iterdir() if p.name.startswith(".")]
    assert leftovers == []
    loaded = store.load("youtube", "default")
    assert loaded.access_token == ts.access_token and loaded.scopes == ["s1"] and loaded.extra == {"k": "v"}
    # status never contains secret values
    blob = json.dumps(store.status({"youtube": ["default"], "meta": ["default"], "tiktok": ["default"]}))
    assert "ACCESS-TOKEN-SENTINEL" not in blob and "REFRESH-TOKEN-SENTINEL" not in blob
    assert '"configured": true' in blob
    assert store.delete("youtube", "default") is True and store.load("youtube", "default") is None


def test_get_valid_raises_with_remediation(tmp_path):
    store = TokenStore(tmp_path / "tokens")
    with pytest.raises(AuthError) as exc:
        store.get_valid("youtube", "default")
    assert "flow-upload auth youtube" in exc.value.remediation


def test_token_store_expiry_logic():
    ts = make_token("tiktok", expires_at=1000.0)
    assert ts.is_expired(now=900.0) is False
    assert ts.is_expired(now=950.0) is True  # within default 60 s skew
    assert ts.is_expired(now=1001.0) is True
    assert make_token("tiktok", expires_at=None).is_expired(now=10**12) is False


def test_store_platform_mapping():
    assert token_store_platform("facebook") == "meta"
    assert token_store_platform("instagram") == "meta"
    assert token_store_platform("youtube") == "youtube"
    assert token_store_platform("tiktok") == "tiktok"


# --------------------------------------------------------------------------- PKCE / URL helpers


def test_pkce_pair_is_s256():
    import base64
    import hashlib

    verifier, challenge = oauth.pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected
    v2, c2 = oauth.pkce_pair("fixed-verifier")
    assert v2 == "fixed-verifier" and c2 == base64.urlsafe_b64encode(hashlib.sha256(b"fixed-verifier").digest()).rstrip(b"=").decode()


def test_build_auth_url_drops_none_values():
    url = oauth.build_auth_url("https://example.test/auth", {"a": "1", "b": None, "scope": "x y"})
    assert url.startswith("https://example.test/auth?")
    assert "a=1" in url and "b=" not in url and "scope=x+y" in url


@pytest.mark.parametrize(
    "pasted,expected",
    [
        ("http://127.0.0.1:8765/callback?code=ABC&state=S1", "ABC"),
        ("https://example.test/cb?state=S1&code=XYZ%2B1", "XYZ+1"),
        ("?code=Q1&state=S1", "Q1"),
        ("JUSTACODE", "JUSTACODE"),
    ],
)
def test_parse_redirect_code_accepts_url_query_or_code(pasted, expected):
    assert oauth.parse_redirect_code(pasted, expected_state="S1") == expected


def test_parse_redirect_code_errors():
    with pytest.raises(AuthError, match="no redirect URL"):
        oauth.parse_redirect_code("   ")
    with pytest.raises(AuthError, match="denied"):
        oauth.parse_redirect_code("http://x/cb?error=access_denied&error_description=User+denied")
    with pytest.raises(AuthError, match="state mismatch"):
        oauth.parse_redirect_code("http://x/cb?code=A&state=OTHER", expected_state="S1")
    with pytest.raises(AuthError, match="no \\?code"):
        oauth.parse_redirect_code("http://x/cb?state=S1")


def test_browser_availability_heuristic():
    assert oauth.browser_available({}) is False  # linux without DISPLAY -> headless
    assert oauth.browser_available({"DISPLAY": ":99"}) is True
    assert oauth.browser_available({"WAYLAND_DISPLAY": "wayland-0"}) is True
    assert oauth.browser_available({"DISPLAY": ":99", "FLOW_UPLOAD_MANUAL": "1"}) is False


# --------------------------------------------------------------------------- headless + loopback flows


def test_headless_copy_paste_flow_prints_url_and_reads_redirect_url():
    printed: list[str] = []
    prompts: list[str] = []
    seen = {}

    def fake_exchange(code: str) -> TokenSet:
        seen["code"] = code
        return make_token("youtube")

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "http://127.0.0.1:8765/callback?code=PASTED-CODE&state=STATE1"

    result = oauth.run_authorization(
        auth_url="https://accounts.google.com/o/oauth2/v2/auth?client_id=x&state=STATE1",
        state="STATE1",
        redirect_uri="http://127.0.0.1:8765/callback",
        exchange=fake_exchange,
        manual=True,
        redirect_url=None,
        stdin=fake_input,
        stdout=printed.append,
        env={},
    )
    assert seen["code"] == "PASTED-CODE"
    joined = "\n".join(printed)
    assert "https://accounts.google.com/o/oauth2/v2/auth?client_id=x&state=STATE1" in joined
    assert "Paste the full redirect URL" in prompts[0]
    assert "http://127.0.0.1:8765/callback" in joined
    assert result.access_token == "ACCESS-TOKEN-SENTINEL"


def test_headless_flow_selected_automatically_when_no_browser(monkeypatch):
    # No DISPLAY in env -> manual flow is chosen even without manual=True
    printed: list[str] = []
    got = {}

    def fake_exchange(code: str) -> TokenSet:
        got["code"] = code
        return make_token("tiktok")

    oauth.run_authorization(
        auth_url="https://www.tiktok.com/v2/auth/authorize/?client_key=k",
        state="S",
        redirect_uri="http://127.0.0.1:8765/callback",
        exchange=fake_exchange,
        manual=None,
        redirect_url=None,
        stdin=lambda prompt: "http://127.0.0.1:8765/callback?code=HEADLESS&state=S",
        stdout=printed.append,
        env={},  # no DISPLAY
    )
    assert got["code"] == "HEADLESS"
    assert any("TikTok" in line or "tiktok.com" in line for line in printed)


def test_noninteractive_redirect_url_skips_prompting():
    called = []
    ts = oauth.run_authorization(
        auth_url="http://auth",
        state="S",
        redirect_uri="http://127.0.0.1:8765/callback",
        exchange=lambda code: (called.append(code) or make_token()),
        manual=False,
        redirect_url="http://127.0.0.1:8765/callback?code=DIRECT&state=S",
        stdin=lambda prompt: (_ for _ in ()).throw(AssertionError("stdin must not be used")),
        stdout=lambda m: None,
        env={"DISPLAY": ":99"},
    )
    assert called == ["DIRECT"] and ts.access_token


def test_loopback_listener_receives_callback_and_exchanges():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    got = {}

    def fake_exchange(code: str) -> TokenSet:
        got["code"] = code
        return make_token("youtube")

    box = {}

    def run():
        try:
            box["result"] = oauth.run_authorization(
                auth_url="http://auth/url",
                state="LS1",
                redirect_uri=redirect_uri,
                exchange=fake_exchange,
                manual=False,
                redirect_url=None,
                stdin=lambda p: "",
                stdout=lambda m: None,
                env={"DISPLAY": ":99"},
                timeout=10.0,
                open_browser=False,
            )
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run)
    t.start()
    # wait for the listener to come up, then simulate the browser redirect
    deadline = time.time() + 5
    resp = None
    while time.time() < deadline:
        try:
            resp = httpx.get(f"{redirect_uri}?code=LOOPBACK-CODE&state=LS1", timeout=1.0)
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    t.join(timeout=10)
    assert resp is not None and resp.status_code == 200 and "authorization received" in resp.text
    assert "error" not in box, box.get("error")
    assert got["code"] == "LOOPBACK-CODE"
    assert box["result"].access_token == "ACCESS-TOKEN-SENTINEL"


def test_loopback_state_mismatch_is_rejected():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    box = {}

    def run():
        try:
            oauth.run_authorization(
                auth_url="http://auth/url",
                state="RIGHT",
                redirect_uri=redirect_uri,
                exchange=lambda code: make_token(),
                manual=False,
                stdin=lambda p: "",
                stdout=lambda m: None,
                env={"DISPLAY": ":99"},
                timeout=10.0,
                open_browser=False,
            )
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=run)
    t.start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            httpx.get(f"{redirect_uri}?code=C&state=WRONG", timeout=1.0)
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    t.join(timeout=10)
    assert isinstance(box.get("error"), AuthError) and "state mismatch" in str(box["error"])


# --------------------------------------------------------------------------- platform flows (mocked HTTP)


def youtube_gateway():
    gw = FakeGateway()

    def token(cap):
        if cap.form_body.get("grant_type") == "refresh_token":
            return {"access_token": "YT-NEW", "expires_in": 3600, "token_type": "Bearer", "scope": "https://www.googleapis.com/auth/youtube.upload"}
        assert cap.form_body["grant_type"] == "authorization_code"
        return {"access_token": "YT-ACCESS", "expires_in": 3600, "refresh_token": "YT-REFRESH", "token_type": "Bearer", "scope": "https://www.googleapis.com/auth/youtube.upload"}

    gw.route("POST", "oauth2.googleapis.com", "/token", token)
    return gw


def test_youtube_bundle_url_and_code_exchange():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    gw = youtube_gateway()
    bundle = flows.youtube_bundle(cfg, "default", client=gw.client(), clock=lambda: 1000.0)
    url = bundle.auth.url
    assert url.startswith(flows.GOOGLE_AUTHORIZE_URL + "?")
    for part in ("client_id=yt-client", "response_type=code", "code_challenge_method=S256", "access_type=offline", "prompt=consent"):
        assert part in url
    assert f"state={bundle.auth.state}" in url
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Fcallback" in url
    assert "scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fyoutube.upload" in url
    assert bundle.code_verifier and f"code_challenge={oauth.pkce_pair(bundle.code_verifier)[1]}" in url

    tokens = bundle.exchange("AUTH-CODE")
    tok_req = gw.requests_for("POST", "oauth2.googleapis.com", "/token")[0]
    assert tok_req.form_body["code"] == "AUTH-CODE"
    assert tok_req.form_body["client_id"] == "yt-client"
    assert tok_req.form_body["client_secret"] == "yt-secret"
    assert tok_req.form_body["grant_type"] == "authorization_code"
    assert tok_req.form_body["code_verifier"] == bundle.code_verifier
    assert tok_req.form_body["redirect_uri"] == "http://127.0.0.1:8765/callback"
    assert tokens.access_token == "YT-ACCESS" and tokens.refresh_token == "YT-REFRESH"
    assert tokens.expires_at == 4600.0


def test_youtube_refresh_keeps_refresh_token_and_updates_access():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    gw = youtube_gateway()
    bundle = flows.youtube_bundle(cfg, "default", client=gw.client(), clock=lambda: 5000.0)
    old = make_token("youtube", access_token="OLD", refresh_token="YT-REFRESH", expires_at=4000.0)
    new = bundle.refresh(old)
    req = gw.requests_for("POST", "oauth2.googleapis.com", "/token")[-1]
    assert req.form_body == {
        "grant_type": "refresh_token",
        "refresh_token": "YT-REFRESH",
        "client_id": "yt-client",
        "client_secret": "yt-secret",
    }
    assert new.access_token == "YT-NEW" and new.refresh_token == "YT-REFRESH" and new.expires_at == 8600.0


def meta_gateway():
    gw = FakeGateway()

    def access_token(cap):
        if cap.query.get("grant_type") == "fb_exchange_token":
            return {"access_token": "LONG-USER-TOKEN", "expires_in": 5184000, "token_type": "bearer"}
        assert cap.query.get("code") == "META-CODE"
        return {"access_token": "SHORT-USER-TOKEN", "token_type": "bearer"}

    gw.route("GET", "graph.facebook.com", "/v21.0/oauth/access_token", access_token)
    gw.route(
        "GET",
        "graph.facebook.com",
        "/v21.0/me/accounts",
        lambda cap: {
            "data": [
                {"id": "PAGE-1", "name": "My Page", "access_token": "PAGE-TOKEN-1"},
                {"id": "PAGE-2", "name": "Other Page", "access_token": "PAGE-TOKEN-2"},
            ]
        },
    )
    gw.route("GET", "graph.facebook.com", "/v21.0/PAGE-1", lambda cap: {"id": "PAGE-1", "instagram_business_account": {"id": "IG-USER-1"}})
    return gw


def test_meta_default_scopes_include_instagram():
    """F2: the default Meta authorisation must request the Instagram scopes too, otherwise the
    Page token cannot publish Instagram Reels (docs §2)."""
    perms = UploaderConfig().validate().meta.permissions
    for scope in ("pages_manage_posts", "pages_read_engagement", "pages_show_list", "instagram_basic", "instagram_content_publish"):
        assert scope in perms
    cfg = config_from_dict({"meta": {"app_id": "meta-app", "app_secret": "meta-secret"}})
    url = flows.meta_bundle(cfg, "default", client=FakeGateway().client()).auth.url
    assert "instagram_basic" in url and "instagram_content_publish" in url


def test_meta_flow_exchanges_to_page_and_ig_tokens():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    gw = meta_gateway()
    bundle = flows.meta_bundle(cfg, "default", client=gw.client(), clock=lambda: 1000.0)
    url = bundle.auth.url
    assert url.startswith("https://www.facebook.com/v21.0/dialog/oauth?")
    assert "client_id=meta-app" in url and "response_type=code" in url
    assert "scope=pages_manage_posts%2Cpages_read_engagement%2Cpages_show_list%2Cinstagram_basic%2Cinstagram_content_publish" in url
    tokens = bundle.exchange("META-CODE")
    assert tokens.platform == "meta"
    assert tokens.access_token == "PAGE-TOKEN-1"          # page token
    assert tokens.refresh_token == "LONG-USER-TOKEN"      # long-lived user token
    assert tokens.extra["page_id"] == "PAGE-1"
    assert tokens.extra["ig_user_id"] == "IG-USER-1"
    assert tokens.extra["graph_version"] == "v21.0"
    assert tokens.expires_at == 1000.0 + 5184000
    # the exchange chain: code -> short, short -> long, me/accounts, page -> ig
    calls = [(r.path, r.query.get("grant_type")) for r in gw.requests]
    assert calls[0] == ("/v21.0/oauth/access_token", None)
    assert calls[1] == ("/v21.0/oauth/access_token", "fb_exchange_token")
    assert calls[2][0] == "/v21.0/me/accounts"
    assert calls[3][0] == "/v21.0/PAGE-1"
    assert gw.requests[3].query["fields"] == "instagram_business_account"


def test_meta_profile_page_id_override_and_refresh():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    cfg.profiles["facebook"]["brand"] = {"page_id": "PAGE-2"}
    gw = meta_gateway()
    gw.route("GET", "graph.facebook.com", "/v21.0/PAGE-2", lambda cap: {"id": "PAGE-2"})
    bundle = flows.meta_bundle(cfg, "brand", client=gw.client(), clock=lambda: 1000.0)
    tokens = bundle.exchange("META-CODE")
    assert tokens.extra["page_id"] == "PAGE-2" and tokens.access_token == "PAGE-TOKEN-2"
    assert tokens.extra["ig_user_id"] is None
    new = bundle.refresh(tokens)
    assert new.access_token == "PAGE-TOKEN-2"  # refresh keeps the profile page_id override
    # refresh re-exchanges the long-lived user token and re-reads pages for the same profile
    req = gw.requests_for("GET", "graph.facebook.com", "/oauth/access_token")[-1]
    assert req.query["fb_exchange_token"] == "LONG-USER-TOKEN"


def tiktok_gateway(error: str | None = None):
    gw = FakeGateway()

    def token(cap):
        if error:
            return {"error": error, "error_description": "bad thing"}
        if cap.form_body.get("grant_type") == "refresh_token":
            return {"access_token": "TT-NEW", "expires_in": 86400, "refresh_token": "TT-REFRESH", "open_id": "OPEN-1", "scope": "video.publish", "token_type": "Bearer"}
        assert cap.form_body["grant_type"] == "authorization_code"
        return {"access_token": "TT-ACCESS", "expires_in": 86400, "refresh_token": "TT-REFRESH", "open_id": "OPEN-1", "scope": "video.publish,user.info.basic", "token_type": "Bearer"}

    gw.route("POST", "open.tiktokapis.com", "/v2/oauth/token/", token)
    return gw


def test_tiktok_bundle_url_and_exchange():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    gw = tiktok_gateway()
    bundle = flows.tiktok_bundle(cfg, "default", client=gw.client(), clock=lambda: 2000.0)
    url = bundle.auth.url
    assert url.startswith(flows.TIKTOK_AUTHORIZE_URL + "?")
    assert "client_key=tt-key" in url and "code_challenge_method=S256" in url
    assert "scope=video.publish%2Cuser.info.basic" in url
    tokens = bundle.exchange("TT-CODE")
    req = gw.requests_for("POST", "open.tiktokapis.com", "/v2/oauth/token/")[0]
    assert req.form_body["code"] == "TT-CODE" and req.form_body["code_verifier"] == bundle.code_verifier
    assert req.form_body["client_key"] == "tt-key" and req.form_body["client_secret"] == "tt-secret"
    assert tokens.access_token == "TT-ACCESS" and tokens.refresh_token == "TT-REFRESH"
    assert tokens.extra["open_id"] == "OPEN-1" and tokens.expires_at == 2000.0 + 86400 and "video.publish" in tokens.scopes
    new = bundle.refresh(tokens)
    assert new.access_token == "TT-NEW" and new.refresh_token == "TT-REFRESH" and new.extra["open_id"] == "OPEN-1"


def test_tiktok_token_error_raises_auth_error():
    cfg = auth_cfg(__import__("pathlib").Path("/tmp"))
    gw = tiktok_gateway(error="invalid_grant")
    bundle = flows.tiktok_bundle(cfg, "default", client=gw.client())
    with pytest.raises(AuthError, match="invalid_grant"):
        bundle.exchange("BAD")


def test_missing_credentials_raise_configuration_error(tmp_path):
    cfg = config_from_dict({"tokens_dir": str(tmp_path / "t"), "state_db": str(tmp_path / "q.sqlite")})
    gw = FakeGateway()
    with pytest.raises(ConfigurationError, match="youtube.client_id"):
        flows.youtube_bundle(cfg, "default", client=gw.client())
    with pytest.raises(ConfigurationError, match="meta.app_id"):
        flows.meta_bundle(cfg, "default", client=gw.client())
    with pytest.raises(ConfigurationError, match="tiktok.client_key"):
        flows.tiktok_bundle(cfg, "default", client=gw.client())


# --------------------------------------------------------------------------- authenticate() end-to-end (non-interactive)


def test_authenticate_youtube_with_redirect_url(tmp_path):
    cfg = auth_cfg(tmp_path)
    gw = youtube_gateway()
    tokens = flows.authenticate(
        "youtube",
        cfg,
        "default",
        redirect_url="http://127.0.0.1:8765/callback?code=REDIRECT-CODE",
        client=gw.client(),
        clock=lambda: 100.0,
    )
    assert tokens.platform == "youtube" and tokens.access_token == "YT-ACCESS"
    assert gw.requests_for("POST", "oauth2.googleapis.com", "/token")[0].form_body["code"] == "REDIRECT-CODE"


def test_authenticate_facebook_stores_under_meta_profile(tmp_path):
    cfg = auth_cfg(tmp_path)
    gw = meta_gateway()
    tokens = flows.authenticate(
        "facebook",
        cfg,
        None,
        redirect_url="http://127.0.0.1:8765/callback?code=META-CODE",
        client=gw.client(),
        clock=lambda: 100.0,
    )
    assert tokens.platform == "meta" and tokens.profile == "default"
    store = TokenStore(cfg.tokens_path())
    store.save(tokens)
    assert store.load("instagram", "default").access_token == "PAGE-TOKEN-1"  # IG reuses the Meta token
    assert store.load("facebook", "default").extra["ig_user_id"] == "IG-USER-1"


def test_refresh_tokens_dispatches_by_platform(tmp_path):
    cfg = auth_cfg(tmp_path)
    gw = youtube_gateway()
    old = make_token("youtube", access_token="OLD", refresh_token="YT-REFRESH", expires_at=1.0)
    new = flows.refresh_tokens("youtube", old, cfg, client=gw.client(), clock=lambda: 100.0)
    assert new.access_token == "YT-NEW"
