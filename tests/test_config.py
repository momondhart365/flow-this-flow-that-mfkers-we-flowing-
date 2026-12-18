import pytest
import yaml

from flow_story.config import Config, apply_cli_overrides, config_from_dict, load_config
from flow_story.errors import ConfigError


def test_defaults_match_the_approved_brief():
    cfg = Config().validate()
    assert cfg.model == "veo-3.1-lite"
    assert cfg.resolution == "720p"
    assert cfg.scene_seconds == 8
    assert cfg.credits_per_clip == 10
    assert cfg.target_seconds == 300
    assert cfg.concurrency == 3
    assert cfg.peak_guard is True
    assert cfg.peak_hours_utc == (14, 17)
    assert cfg.narration_language == "auto"
    assert cfg.llm.enabled is False
    assert cfg.burn_subtitles is True


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"model": "nope"}, "model must be"),
        ({"resolution": "4k"}, "resolution must be"),
        ({"model": "veo-3.1-lite", "scene_seconds": 10}, "supports clip durations"),
        ({"model": "veo-3.1-lite", "resolution": "360p"}, "supports resolutions"),
        ({"credits_per_clip": 0}, "credits_per_clip"),
        ({"target_seconds": 0}, "target_seconds"),
        ({"concurrency": 0}, "concurrency"),
        ({"peak_hours_utc": (17, 14)}, "peak_hours_utc"),
        ({"align_mode": "magic"}, "align_mode"),
        ({"music_volume": 9}, "music_volume"),
        ({"clip_volume": 2}, "clip_volume"),
    ],
)
def test_validation_rejects_bad_values(kwargs, match):
    cfg = Config(**kwargs)
    with pytest.raises(ConfigError, match=match):
        cfg.validate()


def test_omni_flash_allows_720p_10s_and_360p():
    cfg = Config(model="omni-flash-1.2", resolution="360p", scene_seconds=10).validate()
    assert cfg.resolution == "360p" and cfg.scene_seconds == 10


def test_config_from_dict_rejects_unknown_keys():
    with pytest.raises(ConfigError, match="unknown config key: nope"):
        config_from_dict({"nope": 1})
    with pytest.raises(ConfigError, match="llm.nope"):
        config_from_dict({"llm": {"nope": 1}})


def test_load_yaml_config_and_overrides(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "model": "omni-flash-1.2",
                "scene_seconds": 10,
                "target_seconds": 60,
                "concurrency": 2,
                "llm": {"enabled": True, "base_url": "http://localhost:11434/v1"},
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(p)
    assert cfg.model == "omni-flash-1.2" and cfg.target_seconds == 60 and cfg.llm.enabled is True
    cfg2 = apply_cli_overrides(load_config(p), scene_seconds=6)
    assert cfg2.scene_seconds == 6


def test_load_config_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml")


def test_example_config_file_loads():
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "config.example.yaml"
    cfg = load_config(p)
    assert cfg.model == "veo-3.1-lite" and cfg.target_seconds == 300
