"""Configuration: defaults, YAML loading, validation.

Defaults follow the approved brief: Veo 3.1 Lite, 720p, 8 s clips (10 credits each),
300 s target length, concurrency cap 3, 14:00-17:00 UTC peak guard for non-subscribers.
The credit balance is NEVER hardcoded: credits_per_clip is only the *cost* of one clip;
the balance itself is always read live from the Flow UI (see driver.get_credits).
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, asdict
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

MODELS: dict[str, dict[str, Any]] = {
    # name -> gflow-cli --model alias, allowed resolutions, allowed durations (seconds)
    "veo-3.1-lite": {
        "gflow_model": "veo-lite",
        "resolutions": ("720p",),
        "durations": (4, 6, 8),
        "default_credits_per_clip": 10,
    },
    "omni-flash-1.2": {
        "gflow_model": "omni-1.2-flash",
        "resolutions": ("360p", "720p"),
        "durations": (4, 6, 8, 10),
        "default_credits_per_clip": None,  # 1 cr/s at 360p, 3 cr/s at 720p -> set per run
    },
}

RESOLUTIONS = ("360p", "720p")
ALIGN_MODES = ("auto", "whisper", "proportional")


@dataclass
class LLMConfig:
    enabled: bool = False
    base_url: str = "http://localhost:11434/v1"
    model: str = "llama3.1"
    api_key_env: str = "OPENAI_API_KEY"
    timeout_seconds: float = 120.0


@dataclass
class Config:
    model: str = "veo-3.1-lite"
    resolution: str = "720p"
    scene_seconds: int = 8
    credits_per_clip: int = 10
    target_seconds: int = 300
    concurrency: int = 3
    peak_guard: bool = True
    peak_hours_utc: tuple[int, int] = (14, 17)

    narration_language: str = "auto"
    voice: str = "en_US-lessac-medium"
    narration_volume: float = 1.0
    music_volume: float = 0.25
    clip_volume: float = 0.0
    burn_subtitles: bool = True
    align_mode: str = "auto"

    width: int = 1280
    height: int = 720
    fps: int = 24

    llm: LLMConfig = field(default_factory=LLMConfig)

    def validate(self) -> "Config":
        if self.model not in MODELS:
            raise ConfigError(f"model must be one of {sorted(MODELS)}, got {self.model!r}")
        spec = MODELS[self.model]
        if self.resolution not in RESOLUTIONS:
            raise ConfigError(f"resolution must be one of {RESOLUTIONS}, got {self.resolution!r}")
        if self.resolution not in spec["resolutions"]:
            raise ConfigError(
                f"model {self.model} supports resolutions {spec['resolutions']}, "
                f"not {self.resolution}"
            )
        if self.scene_seconds not in spec["durations"]:
            raise ConfigError(
                f"model {self.model} supports clip durations {spec['durations']} s, "
                f"not {self.scene_seconds}"
            )
        if self.credits_per_clip <= 0:
            raise ConfigError("credits_per_clip must be > 0")
        if self.target_seconds <= 0:
            raise ConfigError("target_seconds must be > 0")
        if not (1 <= self.concurrency <= 20):
            raise ConfigError("concurrency must be between 1 and 20")
        if self.peak_hours_utc[0] < 0 or self.peak_hours_utc[1] > 24 or self.peak_hours_utc[0] >= self.peak_hours_utc[1]:
            raise ConfigError("peak_hours_utc must be [start, end] with 0 <= start < end <= 24")
        if self.align_mode not in ALIGN_MODES:
            raise ConfigError(f"align_mode must be one of {ALIGN_MODES}")
        if not (0.0 <= self.music_volume <= 2.0):
            raise ConfigError("music_volume must be within 0..2")
        if not (0.0 <= self.clip_volume <= 1.0):
            raise ConfigError("clip_volume must be within 0..1")
        if self.width < 64 or self.height < 64 or self.fps <= 0:
            raise ConfigError("invalid video geometry")
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _apply_llm(dst: LLMConfig, data: dict[str, Any]) -> None:
    known = {f.name for f in fields(LLMConfig)}
    for key, value in data.items():
        if key not in known:
            raise ConfigError(f"unknown config key: llm.{key}")
        setattr(dst, key, value)


def config_from_dict(data: dict[str, Any] | None) -> Config:
    cfg = Config()
    if not data:
        return cfg.validate()
    known = {f.name for f in fields(Config)}
    for key, value in data.items():
        if key not in known:
            raise ConfigError(f"unknown config key: {key}")
        if key == "llm":
            if not isinstance(value, dict):
                raise ConfigError("llm must be a mapping")
            _apply_llm(cfg.llm, value)
        elif key == "peak_hours_utc":
            if not (isinstance(value, (list, tuple)) and len(value) == 2):
                raise ConfigError("peak_hours_utc must be a two-element list")
            cfg.peak_hours_utc = (int(value[0]), int(value[1]))
        else:
            setattr(cfg, key, value)
    return cfg.validate()


def load_config(path: str | Path | None) -> Config:
    if path is None:
        return Config().validate()
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ConfigError("config file must contain a YAML mapping")
    return config_from_dict(data)


def apply_cli_overrides(cfg: Config, **overrides: Any) -> Config:
    for key, value in overrides.items():
        if value is None:
            continue
        if key not in {f.name for f in fields(Config)}:
            raise ConfigError(f"unknown override: {key}")
        setattr(cfg, key, value)
    return cfg.validate()
