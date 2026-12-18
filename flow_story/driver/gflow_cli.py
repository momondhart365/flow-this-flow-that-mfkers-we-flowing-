"""GFlowCliDriver — live driver that wraps the OSS `gflow-cli` (PyPI gflow-cli==0.119.0).

Why wrap it (S4 spike, Orchestrator Q2): gflow-cli already provides, for a user's own
Google session and against BOTH labs.google/fx/tools/flow and flow.google.com:
  * per-account profile sessions   (`gflow auth login --profile <name>`, `gflow auth status`)
  * live credit balance            (`gflow credits user --profile <name> --json`)
  * text-to-video + wait + download (`gflow video t2v ... --out-dir ... --json`,
    JSON result carries `succeeded` and `local_path` of the downloaded clip)
  * error taxonomy with exit codes (37 insufficient credits, 47 quota, 23 UI selector drift,
    10 WAF, 12/14/15/8/3 auth, 41 content policy, 42/44 network/timeout, ...)
So flow-story does not re-implement a Playwright scraper; it shells out to `gflow`.

UNVERIFIED against the live UI on this VM (no credentials, no display): the exact JSON
field values, exit codes and selector behaviour are taken from the gflow-cli 0.119.0
source, not from a live run. See README "Live smoke checklist".
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

from ..errors import (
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
from ..pool import Account
from .base import FlowDriver, GeneratedClip, gflow_model_alias

# Exit codes from gflow-cli 0.119.0 (gflow_cli/errors.py EXIT_CODE_MAP), covering both
# the legacy numbering and the GFLOW_CLI_EXIT_CODES=2 remapped variants (3, 40, 41, 42,
# 43, 44). Verified against the installed CLI's --help/error text where possible.
_AUTH_CODES = {8, 3, 12, 14, 15, 38}
_CREDIT_CODES = {37, 45}
_RATE_CODES = {4, 40, 47}
_BLOCK_CODES = {10}
_ACCESS_CODES = {39}       # FlowAccessUnavailableError — no entitlement, NOT a ban
_DRIFT_CODES = {23}
_POLICY_CODES = {5, 41}
_TRANSIENT_CODES = {6, 42, 7, 43, 9, 44}
_HOST_MIGRATED_CODES = {36}  # FlowHostMigratedError
_CONFIG_CODES = {11}         # ConfigurationError (pre-submit refusal, no credits spent)


class GFlowCliDriver(FlowDriver):
    name = "gflow-cli"

    def __init__(self, *, binary: str | None = None, timeout_seconds: int = 1800, env: dict[str, str] | None = None) -> None:
        self.binary = binary or shutil.which("gflow") or shutil.which("gflow-cli") or "gflow"
        self.timeout_seconds = timeout_seconds
        self.env = env
        self._last_credits: dict[str, float] = {}

    # -- helpers -----------------------------------------------------------
    def _exec(self, args: Sequence[str], *, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [self.binary, *args]
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout_seconds,
                env=self.env,
            )
        except FileNotFoundError as exc:
            raise FlowStoryError(
                f"gflow CLI not found ({self.binary!r}). Install the live extra: pip install 'flow-story[live]'"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise TransientDriverError(f"gflow timed out after {timeout or self.timeout_seconds}s: {' '.join(args[:3])}") from exc

    @staticmethod
    def _extract_json(stdout: str) -> dict[str, Any]:
        start = stdout.find("{")
        if start < 0:
            raise TransientDriverError("gflow returned no JSON object", raw=stdout[-2000:])
        try:
            payload = json.loads(stdout[start:])
        except json.JSONDecodeError as exc:
            raise TransientDriverError(f"gflow returned unparsable JSON: {exc}", raw=stdout[-2000:]) from exc
        if not isinstance(payload, dict):
            raise TransientDriverError("gflow JSON payload is not an object", raw=stdout[-2000:])
        return payload

    def _raise_for(self, proc: subprocess.CompletedProcess[str]) -> None:
        raise classify_error(proc.returncode, proc.stdout or "", proc.stderr or "")

    # -- FlowDriver API ----------------------------------------------------
    def login_bootstrap(self, account: Account) -> None:
        """Run gflow's headed login bootstrap for this profile (BROWSER=display required)."""
        proc = self._exec(["auth", "login", "--profile", account.name], timeout=600)
        if proc.returncode != 0:
            self._raise_for(proc)

    def auth_status(self, account: Account) -> dict[str, Any]:
        proc = self._exec(["auth", "status", "--profile", account.name], timeout=120)
        if proc.returncode != 0:
            self._raise_for(proc)
        return {"exit_code": proc.returncode, "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}

    def get_credits(self, account: Account) -> float:
        proc = self._exec(["credits", "user", "--profile", account.name, "--json"], timeout=300)
        if proc.returncode != 0:
            self._raise_for(proc)
        payload = self._extract_json(proc.stdout)
        if payload.get("authenticated") is False or payload.get("status") == "error":
            raise AuthRequiredError(
                f"account {account.name}: {payload.get('error') or 'not authenticated'}",
                raw=json.dumps(payload)[:1000],
            )
        credits = payload.get("credits")
        if credits is None:
            raise TransientDriverError(f"credits payload has no 'credits' field for {account.name}", raw=json.dumps(payload)[:1000])
        self._last_credits[account.name] = float(credits)
        return float(credits)

    def generate(
        self,
        account: Account,
        *,
        scene_id: str,
        prompt: str,
        model: str,
        resolution: str,
        seconds: int,
        out_dir: Path,
    ) -> GeneratedClip:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        args = [
            "video", "t2v", prompt,
            "--profile", account.name,
            "--model", gflow_model_alias(model),
            "--aspect", "16:9",
            "--duration", str(seconds),
            "--out-dir", str(out_dir),
            "--json",
        ]
        # gflow-cli 0.119.0 only offers --resolution on models with a resolution row
        # (Omni Flash 1.1/1.2); passing it for Veo 3.1 Lite aborts pre-submit (exit 11).
        # Veo 3.1 Lite renders 720p by default, so the flag is omitted for it.
        if gflow_model_alias(model).startswith("omni"):
            args += ["--resolution", resolution]
        proc = self._exec(args)
        if proc.returncode != 0:
            self._raise_for(proc)
        payload = self._extract_json(proc.stdout)
        if not payload.get("succeeded"):
            reasons = payload.get("failure_reasons") or [payload.get("error_message") or "generation failed"]
            raise classify_error(proc.returncode, "", " ".join(str(r) for r in reasons))
        local_path = payload.get("local_path")
        if not local_path or not Path(local_path).is_file():
            raise TransientDriverError(
                f"gflow reported success but local_path is missing for {scene_id}",
                raw=json.dumps(payload)[:1000],
            )
        path = Path(local_path)
        if not path.name.startswith(scene_id):
            # keep a deterministic, scene-scoped filename for the manifest
            target = out_dir / f"{scene_id}{path.suffix or '.mp4'}"
            if target.resolve() != path.resolve():
                path.replace(target)
            path = target
        handle = {"local_path": str(path), "media_id": payload.get("media_id"), "payload": payload}
        return GeneratedClip(
            scene_id=scene_id,
            path=path,
            duration=_probe_duration(path),
            credits_after=self._credits_after_generation(account),
            account=account.name,
            handle=handle,
            meta={"model": model, "resolution": resolution, "requested_seconds": seconds, "media_id": payload.get("media_id")},
        )

    def _credits_after_generation(self, account: Account) -> float | None:
        """Live post-spend balance: re-read from Flow after the clip completed.

        The pre-generation value cached in `_last_credits` is the balance BEFORE the
        spend and must never be recorded as the post-generation one. If the re-read
        fails (session hiccup, CLI error) return None so the caller falls back to
        `pre_generation_balance - cost` instead of a stale number.
        """
        try:
            return self.get_credits(account)
        except DriverError:
            return None

    def wait(self, account: Account, handle: dict[str, Any]) -> None:
        # `video t2v` already polls until terminal before returning.
        if not Path(handle.get("local_path", "")).is_file():
            raise TransientDriverError("gflow t2v finished but the downloaded file is missing", raw=json.dumps(handle)[:500])

    def download(self, account: Account, handle: dict[str, Any], dest: Path) -> Path:
        return super().download(account, handle, dest)


def classify_error(exit_code: int, stdout: str, stderr: str) -> DriverError:
    """Map a gflow-cli failure to flow-story's error taxonomy."""
    text = f"{stdout}\n{stderr}".lower()
    raw = (stderr or stdout)[-1500:]
    if exit_code in _CREDIT_CODES or "insufficient credit" in text or "not enough credit" in text:
        return CreditsExhaustedError(f"gflow exit {exit_code}: insufficient credits", raw=raw)
    if exit_code in _AUTH_CODES or "not authenticated" in text or "sign in" in text or "login required" in text:
        return AuthRequiredError(f"gflow exit {exit_code}: authentication required", raw=raw)
    if exit_code in _RATE_CODES or "rate limit" in text or "too many requests" in text or "quota" in text:
        return RateLimitedError(f"gflow exit {exit_code}: rate limited / quota", raw=raw)
    if exit_code in _BLOCK_CODES or "captcha" in text or "unusual traffic" in text or "waf" in text:
        return CaptchaOrBlockError(f"gflow exit {exit_code}: captcha / WAF block", raw=raw)
    if exit_code in _ACCESS_CODES:
        return FlowAccessUnavailableError(
            f"gflow exit {exit_code}: Flow access/entitlement unavailable for this account (not a ban)", raw=raw
        )
    if exit_code in _HOST_MIGRATED_CODES:
        return HostMigratedError(
            f"gflow exit {exit_code}: Flow host migrated — update gflow-cli (pip install -U gflow-cli)", raw=raw
        )
    if exit_code in _CONFIG_CODES:
        return ConfigurationError(
            f"gflow exit {exit_code}: request refused before submit (configuration/model mismatch; no credits spent)", raw=raw
        )
    if exit_code in _DRIFT_CODES or "selector" in text and "drift" in text:
        return SelectorDriftError(f"gflow exit {exit_code}: Flow UI selectors drifted", raw=raw)
    if exit_code in _POLICY_CODES or "content policy" in text or "policy violation" in text:
        return ContentBlockedError(f"gflow exit {exit_code}: content policy", raw=raw)
    if "14:00" in text or "peak hour" in text or "try again later" in text and "credit" in text:
        return PeakHoursBlockedError(f"gflow exit {exit_code}: peak-hour restriction", raw=raw)
    if "suspend" in text or "banned" in text or "account disabled" in text:
        return AccountBannedError(f"gflow exit {exit_code}: account banned/suspended", raw=raw)
    if exit_code in _TRANSIENT_CODES or "timeout" in text or "network" in text:
        return TransientDriverError(f"gflow exit {exit_code}: transient failure", raw=raw)
    return DriverError(f"gflow exit {exit_code}: {raw.strip().splitlines()[-1] if raw.strip() else 'unknown error'}", raw=raw)


def _probe_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None
