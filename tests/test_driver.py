import json
import os
import stat
import sys
from pathlib import Path

import pytest

from flow_story.driver import GFlowCliDriver, MockDriver, classify_error, gflow_model_alias
from flow_story.errors import (
    AccountBannedError,
    AuthRequiredError,
    CaptchaOrBlockError,
    ConfigurationError,
    ContentBlockedError,
    CreditsExhaustedError,
    DriverError,
    FlowAccessUnavailableError,
    FlowStoryError,
    HostMigratedError,
    PeakHoursBlockedError,
    RateLimitedError,
    SelectorDriftError,
    TransientDriverError,
)
from flow_story.pool import Account

FAKE_GFLOW = r'''#!{python}
import json, os, sys
args = sys.argv[1:]
mode = os.environ.get("FAKE_GFLOW_MODE", "ok")
log = os.environ.get("FAKE_GFLOW_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(args) + "\n")
if args and args[0] == "auth":
    if mode == "auth":
        sys.exit(12)
    sys.exit(0)
if args and args[0] == "credits":
    if mode == "auth":
        print("not authenticated", file=sys.stderr)
        sys.exit(8)
    if mode == "unauth_json":
        print(json.dumps({{"status": "error", "authenticated": False, "error": "session expired"}}))
        sys.exit(0)
    if mode == "prepost":
        counter = os.environ["FAKE_GFLOW_COUNTER"]
        n = int(open(counter).read()) if os.path.exists(counter) else 0
        open(counter, "w").write(str(n + 1))
        print(json.dumps({{"status": "ok", "profile": "a1", "authenticated": True, "credits": 50 if n == 0 else 40}}))
        sys.exit(0)
    print("INFO reading profile cache")
    print(json.dumps({{"status": "ok", "profile": "a1", "authenticated": True, "credits": 50 if mode == "ok" else 7}}))
    sys.exit(0)
if args and args[0] == "video":
    if mode == "insufficient":
        print("Insufficient credits for this generation", file=sys.stderr)
        sys.exit(37)
    if mode == "ratelimit":
        print("rate limit exceeded", file=sys.stderr)
        sys.exit(40)
    if mode == "peak":
        print("non-subscribers cannot generate between 14:00 and 17:00 UTC", file=sys.stderr)
        sys.exit(1)
    if mode == "failed":
        print(json.dumps({{"status": "fail", "succeeded": False, "failure_reasons": ["content policy violation"]}}))
        sys.exit(0)
    out_dir = args[args.index("--out-dir") + 1]
    path = os.path.join(out_dir, "flow_media_12345.mp4")
    with open(path, "wb") as fh:
        fh.write(b"FAKE-CLIP-DATA")
    print(json.dumps({{"status": "ok", "succeeded": True, "local_path": path, "media_id": "media-12345", "generation_status": "MEDIA_GENERATION_STATUS_SUCCESSFUL", "failure_reasons": []}}))
    sys.exit(0)
sys.exit(2)
'''


@pytest.fixture()
def fake_gflow(tmp_path):
    binary = tmp_path / "gflow"
    binary.write_text(FAKE_GFLOW.format(python=sys.executable), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "args.log"

    def make(mode: str = "ok") -> GFlowCliDriver:
        env = {**os.environ, "FAKE_GFLOW_MODE": mode, "FAKE_GFLOW_LOG": str(log)}
        return GFlowCliDriver(binary=str(binary), env=env)

    make.log = log  # type: ignore[attr-defined]
    return make


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


ACCOUNT = Account(name="a1", email="a1@example.com")


# --- credits --------------------------------------------------------------------


def test_get_credits_reads_live_balance_from_json(fake_gflow):
    driver = fake_gflow("ok")
    assert driver.get_credits(ACCOUNT) == 50.0
    call = _calls(fake_gflow.log)[0]
    assert call == ["credits", "user", "--profile", "a1", "--json"]


def test_get_credits_reflects_whatever_the_ui_reports(fake_gflow):
    assert fake_gflow("low").get_credits(ACCOUNT) == 7.0


def test_get_credits_auth_failure_raises_auth_required(fake_gflow):
    with pytest.raises(AuthRequiredError):
        fake_gflow("auth").get_credits(ACCOUNT)


def test_get_credits_unauthenticated_payload_raises_auth_required(fake_gflow):
    with pytest.raises(AuthRequiredError, match="session expired"):
        fake_gflow("unauth_json").get_credits(ACCOUNT)


# --- generate -------------------------------------------------------------------


def test_generate_t2v_command_is_scoped_per_profile_and_downloads(fake_gflow, tmp_path):
    driver = fake_gflow("ok")
    out_dir = tmp_path / "clips"
    clip = driver.generate(
        ACCOUNT,
        scene_id="scene_003",
        prompt="A lighthouse in a storm.",
        model="veo-3.1-lite",
        resolution="720p",
        seconds=8,
        out_dir=out_dir,
    )
    assert clip.path == out_dir / "scene_003.mp4"
    assert clip.path.read_bytes() == b"FAKE-CLIP-DATA"
    assert clip.meta["media_id"] == "media-12345"
    call = _calls(fake_gflow.log)[0]
    assert call[:3] == ["video", "t2v", "A lighthouse in a storm."]
    assert "--profile" in call and call[call.index("--profile") + 1] == "a1"
    assert call[call.index("--model") + 1] == "veo-lite"
    assert call[call.index("--duration") + 1] == "8"
    assert call[call.index("--aspect") + 1] == "16:9"
    assert call[call.index("--out-dir") + 1] == str(out_dir)
    assert "--json" in call
    # gflow-cli 0.119.0 refuses --resolution for Veo models (exit 11) -> omitted
    assert "--resolution" not in call
    # wait() accepts the returned handle
    driver.wait(ACCOUNT, clip.handle)


def test_generate_records_post_spend_balance_not_pre_spend(fake_gflow, tmp_path):
    counter = tmp_path / "credits_counter"
    env = {**os.environ, "FAKE_GFLOW_MODE": "prepost", "FAKE_GFLOW_LOG": str(fake_gflow.log), "FAKE_GFLOW_COUNTER": str(counter)}
    driver = GFlowCliDriver(binary=str(Path(fake_gflow.log).parent / "gflow"), env=env)
    account = Account(name="a1")
    assert driver.get_credits(account) == 50.0  # live pre-generation read
    clip = driver.generate(
        account, scene_id="scene_001", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path / "clips"
    )
    # credits_after must come from a fresh post-generation read (40), never 50
    assert clip.credits_after == 40.0
    credits_calls = [c for c in _calls(fake_gflow.log) if c[0] == "credits"]
    assert len(credits_calls) == 2


def test_generate_credits_after_is_none_when_reread_fails(fake_gflow, tmp_path, monkeypatch):
    driver = fake_gflow("ok")
    calls = {"n": 0}
    from flow_story.errors import AuthRequiredError as _Auth

    def flaky_get_credits(account):
        calls["n"] += 1
        if calls["n"] == 1:
            return 50.0
        raise _Auth("session glitch")

    monkeypatch.setattr(driver, "get_credits", flaky_get_credits)
    assert driver.get_credits(ACCOUNT) == 50.0  # pre-generation read succeeds
    clip = driver.generate(ACCOUNT, scene_id="s1", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path / "clips")
    assert clip.credits_after is None  # caller falls back to pre_balance - cost


def test_generate_passes_resolution_for_omni_models(fake_gflow, tmp_path):
    driver = fake_gflow("ok")
    driver.generate(
        ACCOUNT, scene_id="scene_001", prompt="p", model="omni-flash-1.2", resolution="360p", seconds=8, out_dir=tmp_path
    )
    call = _calls(fake_gflow.log)[0]
    assert call[call.index("--model") + 1] == "omni-1.2-flash"
    assert call[call.index("--resolution") + 1] == "360p"


def test_generate_insufficient_credits(fake_gflow, tmp_path):
    with pytest.raises(CreditsExhaustedError):
        fake_gflow("insufficient").generate(
            ACCOUNT, scene_id="scene_001", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path
        )


def test_generate_rate_limit(fake_gflow, tmp_path):
    with pytest.raises(RateLimitedError):
        fake_gflow("ratelimit").generate(
            ACCOUNT, scene_id="scene_001", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path
        )


def test_generate_peak_hours_message(fake_gflow, tmp_path):
    with pytest.raises(PeakHoursBlockedError):
        fake_gflow("peak").generate(
            ACCOUNT, scene_id="scene_001", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path
        )


def test_generate_failed_payload_is_classified(fake_gflow, tmp_path):
    with pytest.raises(ContentBlockedError):
        fake_gflow("failed").generate(
            ACCOUNT, scene_id="scene_001", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path
        )


def test_generate_missing_local_path_is_transient(fake_gflow, tmp_path, monkeypatch):
    driver = fake_gflow("ok")
    monkeypatch.setattr(driver, "_extract_json", lambda stdout: {"status": "ok", "succeeded": True, "local_path": str(tmp_path / "nope.mp4")})
    with pytest.raises(TransientDriverError, match="local_path is missing"):
        driver.generate(ACCOUNT, scene_id="s1", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path)


# --- login bootstrap ------------------------------------------------------------


def test_login_bootstrap_runs_auth_login(fake_gflow):
    driver = fake_gflow("ok")
    driver.login_bootstrap(ACCOUNT)
    assert _calls(fake_gflow.log)[0] == ["auth", "login", "--profile", "a1"]


def test_login_bootstrap_failure_raises_auth(fake_gflow):
    with pytest.raises(AuthRequiredError):
        fake_gflow("auth").login_bootstrap(ACCOUNT)


def test_missing_gflow_binary_is_a_clear_error(tmp_path):
    driver = GFlowCliDriver(binary=str(tmp_path / "no-such-gflow"))
    with pytest.raises(FlowStoryError, match="gflow CLI not found"):
        driver.get_credits(ACCOUNT)


# --- classification table --------------------------------------------------------


@pytest.mark.parametrize(
    "code,text,expected",
    [
        (37, "", CreditsExhaustedError),
        (0, "insufficient credits", CreditsExhaustedError),
        (8, "", AuthRequiredError),
        (12, "", AuthRequiredError),
        (14, "", AuthRequiredError),
        (50, "not authenticated", AuthRequiredError),
        (39, "", FlowAccessUnavailableError),
        (36, "", HostMigratedError),
        (11, "", ConfigurationError),
        (40, "", RateLimitedError),
        (47, "", RateLimitedError),
        (10, "", CaptchaOrBlockError),
        (55, "unusual traffic captcha", CaptchaOrBlockError),
        (23, "", SelectorDriftError),
        (41, "", ContentBlockedError),
        (42, "", TransientDriverError),
        (1, "non-subscribers cannot generate between 14:00 and 17:00 UTC", PeakHoursBlockedError),
        (1, "account suspended", AccountBannedError),
        (99, "something odd", DriverError),
    ],
)
def test_classify_error(code, text, expected):
    exc = classify_error(code, "", text)
    assert type(exc) is expected


def test_gflow_model_alias():
    assert gflow_model_alias("veo-3.1-lite") == "veo-lite"
    assert gflow_model_alias("omni-flash-1.2") == "omni-1.2-flash"
    with pytest.raises(ValueError):
        gflow_model_alias("unknown")


# --- MockDriver -----------------------------------------------------------------


def test_mock_driver_is_offline_and_deducts_credits(tmp_path, requires_ffmpeg):
    driver = MockDriver(tmp_path, start_credits=20, cost_per_clip=10)
    acc = Account(name="m1")
    assert driver.get_credits(acc) == 20
    c1 = driver.generate(acc, scene_id="scene_001", prompt="p1", model="veo-3.1-lite", resolution="720p", seconds=2, out_dir=tmp_path / "clips")
    assert c1.path.is_file() and c1.credits_after == 10
    assert c1.duration is not None and 1.5 < c1.duration < 2.6
    c2 = driver.generate(acc, scene_id="scene_002", prompt="p2", model="veo-3.1-lite", resolution="720p", seconds=2, out_dir=tmp_path / "clips")
    assert c2.credits_after == 0
    with pytest.raises(CreditsExhaustedError):
        driver.generate(acc, scene_id="scene_003", prompt="p3", model="veo-3.1-lite", resolution="720p", seconds=2, out_dir=tmp_path / "clips")


def test_mock_driver_fail_plan_injection(tmp_path, requires_ffmpeg):
    driver = MockDriver(tmp_path, fail_plan={"scene_002": [RateLimitedError("429")]})
    acc = Account(name="m1")
    with pytest.raises(RateLimitedError):
        driver.generate(acc, scene_id="scene_002", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=2, out_dir=tmp_path)
    clip = driver.generate(acc, scene_id="scene_002", prompt="p", model="veo-3.1-lite", resolution="720p", seconds=2, out_dir=tmp_path)
    assert clip.path.is_file()
