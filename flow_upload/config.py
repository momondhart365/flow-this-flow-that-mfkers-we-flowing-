"""Uploader configuration: YAML file + environment overrides, profiles per platform.

Secrets (client ids/secrets) come from the environment when set; the YAML file only
holds non-secret settings and profile names. Tokens live in the TokenStore, never here.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigurationError
from .limits import PLATFORMS

DEFAULT_TOKENS_DIR = "~/.config/flow-upload/tokens"
DEFAULT_STATE_DB = "~/.local/state/flow-upload/queue.sqlite"
DEFAULT_CONFIG_PATH = "uploader.yaml"
ENV_CONFIG = "FLOW_UPLOAD_CONFIG"
ENV_TOKENS_DIR = "FLOW_UPLOAD_TOKENS_DIR"
ENV_STATE_DB = "FLOW_UPLOAD_STATE_DB"


@dataclass
class LLMConfig:
    enabled: bool = False
    base_url: str = "http://localhost:11434/v1"
    model: str = "llama3.1"
    api_key_env: str = "OPENAI_API_KEY"
    timeout_seconds: float = 120.0


@dataclass
class ShortformConfig:
    mode: str = "auto"            # auto | off
    vertical: str = "crop"        # crop | pad-blur
    longform: bool = False        # opt-out: never split/convert, validate as long-form
    width: int = 1080
    height: int = 1920
    fps: int = 30


@dataclass
class ThumbnailConfig:
    at: float | None = None       # seconds; None = min(2.0, 10% of duration)


@dataclass
class QueueConfig:
    max_attempts: int = 3
    backoff_seconds: float = 60.0
    poll_interval_seconds: float = 5.0


@dataclass
class YouTubeConfig:
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    scopes: list[str] = field(default_factory=list)  # empty -> auth.flows.DEFAULT_YOUTUBE_SCOPES


@dataclass
class MetaConfig:
    app_id: str = ""
    app_secret: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    graph_version: str = "v21.0"
    # Facebook Login scopes for BOTH Facebook Reels and Instagram Reels: the Page token can only
    # publish IG Reels when the app was authorised with the Instagram scopes too (F2).
    permissions: list[str] = field(
        default_factory=lambda: [
            "pages_manage_posts",
            "pages_read_engagement",
            "pages_show_list",
            "instagram_basic",
            "instagram_content_publish",
        ]
    )


@dataclass
class TikTokConfig:
    client_key: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    scopes: list[str] = field(default_factory=list)  # empty -> auth.flows.DEFAULT_TIKTOK_SCOPES


@dataclass
class UploaderConfig:
    profile: str = "default"
    privacy: str = "private"      # public | private | unlisted  (mapped per platform)
    ai_disclosure: bool = True
    category_id: str = "22"
    language: str = "en"
    default_tags: list[str] = field(default_factory=lambda: ["story", "ai", "shorts"])
    default_hashtags: list[str] = field(default_factory=lambda: ["#story", "#ai", "#shorts"])
    tokens_dir: str = DEFAULT_TOKENS_DIR
    state_db: str = DEFAULT_STATE_DB
    shortform: ShortformConfig = field(default_factory=ShortformConfig)
    thumbnail: ThumbnailConfig = field(default_factory=ThumbnailConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    youtube: YouTubeConfig = field(default_factory=YouTubeConfig)
    meta: MetaConfig = field(default_factory=MetaConfig)
    tiktok: TikTokConfig = field(default_factory=TikTokConfig)
    # platform -> profile name -> per-profile settings (v1: exactly one profile per platform,
    # the schema allows more profiles later)
    profiles: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {p: {"default": {}} for p in PLATFORMS}
    )

    # -- helpers -----------------------------------------------------------
    def validate(self) -> "UploaderConfig":
        if self.privacy not in ("public", "private", "unlisted"):
            raise ConfigurationError(f"privacy must be public|private|unlisted, got {self.privacy!r}")
        if self.shortform.mode not in ("auto", "off"):
            raise ConfigurationError(f"shortform.mode must be auto|off, got {self.shortform.mode!r}")
        if self.shortform.vertical not in ("crop", "pad-blur"):
            raise ConfigurationError(f"shortform.vertical must be crop|pad-blur, got {self.shortform.vertical!r}")
        if self.queue.max_attempts < 1:
            raise ConfigurationError("queue.max_attempts must be >= 1")
        if not (64 <= self.shortform.width <= 4096 and 64 <= self.shortform.height <= 4096):
            raise ConfigurationError("shortform width/height out of range")
        for platform in PLATFORMS:
            if platform not in self.profiles or not isinstance(self.profiles[platform], dict) or not self.profiles[platform]:
                raise ConfigurationError(f"profiles.{platform} must define at least one profile (e.g. default: {{}})")
        return self

    def profile_names(self, platform: str) -> list[str]:
        return list(self.profiles.get(platform, {}).keys())

    def resolve_profile(self, platform: str, profile: str | None = None) -> str:
        name = profile or self.profile or "default"
        if name not in self.profiles.get(platform, {}):
            raise ConfigurationError(
                f"unknown profile {name!r} for {platform}; defined: {sorted(self.profiles.get(platform, {}))}"
            )
        return name

    def profile_settings(self, platform: str, profile: str | None = None) -> dict[str, Any]:
        name = self.resolve_profile(platform, profile)
        return dict(self.profiles[platform].get(name, {}) or {})

    def tokens_path(self) -> Path:
        return Path(self.tokens_dir).expanduser()

    def state_path(self) -> Path:
        return Path(self.state_db).expanduser()


def _apply_dataclass(obj: Any, data: dict[str, Any], prefix: str = "") -> None:
    known = {f.name for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ConfigurationError(f"unknown config key: {prefix}{key}")
        current = getattr(obj, key)
        if isinstance(current, (YouTubeConfig, MetaConfig, TikTokConfig, ShortformConfig, ThumbnailConfig, QueueConfig, LLMConfig)):
            if not isinstance(value, dict):
                raise ConfigurationError(f"{prefix}{key} must be a mapping")
            _apply_dataclass(current, value, prefix=f"{prefix}{key}.")
        else:
            setattr(obj, key, value)


def config_from_dict(data: dict[str, Any] | None) -> UploaderConfig:
    cfg = UploaderConfig()
    if not data:
        return cfg.validate()
    if "uploader" in data and isinstance(data["uploader"], dict):
        data = data["uploader"]
    known = {f.name for f in fields(UploaderConfig)} - {"profiles"}
    for key, value in data.items():
        if key == "profiles":
            _apply_profiles(cfg, value)
            continue
        if key not in known:
            raise ConfigurationError(f"unknown config key: {key}")
        current = getattr(cfg, key)
        if isinstance(current, (YouTubeConfig, MetaConfig, TikTokConfig, ShortformConfig, ThumbnailConfig, QueueConfig, LLMConfig)):
            if not isinstance(value, dict):
                raise ConfigurationError(f"{key} must be a mapping")
            _apply_dataclass(current, value, prefix=f"{key}.")
        else:
            setattr(cfg, key, value)
    return cfg.validate()


def _apply_profiles(cfg: UploaderConfig, value: Any) -> None:
    if not isinstance(value, dict):
        raise ConfigurationError("profiles must be a mapping: platform -> profile name -> settings")
    profiles: dict[str, dict[str, dict[str, Any]]] = {p: {} for p in PLATFORMS}
    for platform, entries in value.items():
        if platform not in PLATFORMS:
            raise ConfigurationError(f"profiles: unknown platform {platform!r}")
        if isinstance(entries, list):  # shorthand: [default, second] -> {'default': {}, 'second': {}}
            entries = {str(name): {} for name in entries}
        if not isinstance(entries, dict):
            raise ConfigurationError(f"profiles.{platform} must be a mapping of profile name -> settings")
        for name, settings in entries.items():
            if settings is None:
                settings = {}
            if not isinstance(settings, dict):
                raise ConfigurationError(f"profiles.{platform}.{name} must be a mapping")
            profiles[platform][str(name)] = settings
    cfg.profiles = profiles


def _apply_env(cfg: UploaderConfig, env: dict[str, str]) -> UploaderConfig:
    """Environment overrides: credential names and storage locations only."""
    if env.get(ENV_TOKENS_DIR):
        cfg.tokens_dir = env[ENV_TOKENS_DIR]
    if env.get(ENV_STATE_DB):
        cfg.state_db = env[ENV_STATE_DB]
    if env.get("FLOW_UPLOAD_YT_CLIENT_ID"):
        cfg.youtube.client_id = env["FLOW_UPLOAD_YT_CLIENT_ID"]
    if env.get("FLOW_UPLOAD_YT_CLIENT_SECRET"):
        cfg.youtube.client_secret = env["FLOW_UPLOAD_YT_CLIENT_SECRET"]
    if env.get("FLOW_UPLOAD_META_APP_ID"):
        cfg.meta.app_id = env["FLOW_UPLOAD_META_APP_ID"]
    if env.get("FLOW_UPLOAD_META_APP_SECRET"):
        cfg.meta.app_secret = env["FLOW_UPLOAD_META_APP_SECRET"]
    if env.get("FLOW_UPLOAD_TIKTOK_CLIENT_KEY"):
        cfg.tiktok.client_key = env["FLOW_UPLOAD_TIKTOK_CLIENT_KEY"]
    if env.get("FLOW_UPLOAD_TIKTOK_CLIENT_SECRET"):
        cfg.tiktok.client_secret = env["FLOW_UPLOAD_TIKTOK_CLIENT_SECRET"]
    if env.get("FLOW_UPLOAD_PROFILE"):
        cfg.profile = env["FLOW_UPLOAD_PROFILE"]
    return cfg


def load_uploader_config(path: str | Path | None = None, env: dict[str, str] | None = None) -> UploaderConfig:
    """Load YAML config (optional) and apply env overrides. A missing default file is fine."""
    env = env if env is not None else os.environ
    resolved = path or env.get(ENV_CONFIG) or DEFAULT_CONFIG_PATH
    cfg = UploaderConfig()
    p = Path(resolved).expanduser()
    if path is not None or p.is_file():
        if not p.is_file():
            raise ConfigurationError(f"uploader config not found: {p}")
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigurationError("uploader config must be a YAML mapping")
        cfg = config_from_dict(raw)
    return _apply_env(cfg, env).validate()


def credentials_configured(cfg: UploaderConfig, platform: str) -> bool:
    if platform == "youtube":
        return bool(cfg.youtube.client_id and cfg.youtube.client_secret)
    if platform in ("facebook", "instagram"):
        return bool(cfg.meta.app_id and cfg.meta.app_secret)
    if platform == "tiktok":
        return bool(cfg.tiktok.client_key and cfg.tiktok.client_secret)
    return False
