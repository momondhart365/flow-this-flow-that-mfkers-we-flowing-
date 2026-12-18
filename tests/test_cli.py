"""CLI-level checks for the README step-by-step flow (F1/F4/F5)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from flow_story.cli import main

STORY = "A lighthouse blinked once over the bay. A small boat turned toward home. The keeper smiled and banked the lamp."


def test_login_dry_run_is_a_real_noop(capsys, tmp_path):
    # no accounts file in cwd and no browser: --dry-run must simply return 0
    rc = main(["login", "--dry-run", "--account", "a1"])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""  # no JSON, no noise on stdout
    assert "dry-run" in captured.err and "a1" in captured.err


def test_plan_generate_assemble_readme_sequence_with_clean_json(requires_ffmpeg, tmp_path, capsys, monkeypatch):
    """The literal README 'Step by step' sequence must work as written:

        flow-story plan --story S --out scenes.json --target-seconds 16
        flow-story generate --plan scenes.json --workdir work --dry-run
        flow-story assemble --workdir work --out out/final.mp4 --dry-run

    and every command's stdout must be parseable JSON on its own (logs on stderr).
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "story.txt").write_text(STORY, encoding="utf-8")

    rc = main(["plan", "--story", "story.txt", "--out", "scenes.json", "--target-seconds", "16"])
    plan_out = capsys.readouterr()
    assert rc == 0
    plan_json = json.loads(plan_out.out)
    assert plan_json["scene_count"] == 2

    rc = main(["generate", "--plan", "scenes.json", "--workdir", "work", "--dry-run"])
    gen_out = capsys.readouterr()
    assert rc == 0
    gen_json = json.loads(gen_out.out)  # stdout is pure JSON (F4)
    assert gen_json["status"] == "complete" and gen_json["done"] == 2
    assert "[generate] copied plan" in gen_out.err  # logs went to stderr
    assert (tmp_path / "work" / "scenes.json").is_file()  # F1: plan copied into workdir

    rc = main(["assemble", "--workdir", "work", "--out", "out/final.mp4", "--dry-run"])
    asm_out = capsys.readouterr()
    assert rc == 0, asm_out.err
    asm_json = json.loads(asm_out.out)
    assert asm_json["status"] == "complete"
    assert Path(asm_json["output"]).is_file()
    assert asm_json["video"]["codec"] == "h264" and asm_json["audio"]["codec"] == "aac"
    assert "[assemble]" in asm_out.err and "[tts]" in asm_out.err


def test_generate_selection_keeps_full_plan_in_workdir(requires_ffmpeg, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "story.txt").write_text(STORY, encoding="utf-8")
    assert main(["plan", "--story", "story.txt", "--out", "plans/scenes.json", "--target-seconds", "16"]) == 0
    capsys.readouterr()
    rc = main(["generate", "--plan", "plans/scenes.json", "--workdir", "work", "--dry-run", "--scenes", "1"])
    captured = capsys.readouterr()
    assert rc == 0
    data = json.loads(captured.out)
    assert data["done"] == 1 and data["total"] == 1
    # the copied plan is the FULL plan (2 scenes), not the filtered selection
    full = json.loads((tmp_path / "work" / "scenes.json").read_text())
    assert len(full["scenes"]) == 2
    assert (tmp_path / "work" / "clips" / "scene_001.mp4").is_file()


def test_config_error_exit_code(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc = main(["plan", "--story", "nope.txt", "--out", "x.json"])
    assert rc == 1
    err = capsys.readouterr()
    assert "error:" in err.err and err.out == ""
