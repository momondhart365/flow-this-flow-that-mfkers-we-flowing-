import json
import httpx
import pytest

from flow_story.cli import main
from flow_story.config import Config
from flow_story.errors import SchemaError
from flow_story.planner import (
    plan_scenes,
    plan_scenes_llm,
    scenes_digest,
    scenes_summary,
    split_sentences,
    tail_words,
    validate_scenes,
    write_scenes,
)


# --- AC2: plan run on the bundled 300 s sample ---------------------------------


def test_ac2_scene_count_matches_target_within_10_percent(scenes_300):
    scenes = scenes_300["scenes"]
    planned = len(scenes) * scenes_300["scene_seconds"]
    assert abs(planned - 300) <= 300 * 0.10
    assert planned == 304
    assert scenes_300["planned_seconds"] == 304


def test_ac2_every_scene_has_required_fields(scenes_300):
    for i, scene in enumerate(scenes_300["scenes"]):
        assert scene["id"] == f"scene_{i + 1:03d}"
        assert scene["index"] == i
        assert scene["prompt"].strip()
        assert scene["text"].strip()
        assert scene["target_seconds"] == 8
        assert scenes_300["style_bible"] in scene["prompt"]


def test_ac2_consecutive_scenes_carry_continuity_reference(scenes_300):
    scenes = scenes_300["scenes"]
    assert scenes[0]["prev_scene_tail"] is None
    for prev, cur in zip(scenes, scenes[1:]):
        assert cur["prev_scene_tail"] == tail_words(prev["text"])
        assert cur["prev_scene_tail"] in cur["prompt"]
        assert cur["prev_scene_tail"] in cur["continuity_ref"]
    summary = scenes_summary(scenes_300)
    assert summary["with_continuity_ref"] == len(scenes) - 1


def test_ac2_story_text_is_preserved_in_order(scenes_300, sample_story):
    joined = " ".join(s["text"] for s in scenes_300["scenes"])
    assert joined == " ".join(sample_story.split("\n", 2)[-1].split())


def test_ac2_deterministic_byte_for_byte(scenes_300, sample_story, tmp_path):
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    write_scenes(scenes_300, str(a))
    again = plan_scenes(sample_story, target_seconds=300, scene_seconds=8)
    write_scenes(again, str(b))
    assert a.read_bytes() == b.read_bytes()
    assert scenes_digest(scenes_300) == scenes_digest(again)


def test_ac2_cli_plan_exits_zero_and_writes_schema_valid_json(sample_story, tmp_path, capsys):
    out = tmp_path / "scenes.json"
    code = main(["plan", "--story", str(_story_file(tmp_path, sample_story)), "--out", str(out), "--target-seconds", "300"])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["scene_count"] == 38
    assert printed["deviation_pct"] <= 10.0
    data = json.loads(out.read_text(encoding="utf-8"))
    validate_scenes(data, require_schema=True)
    assert data["model"] == "veo-3.1-lite"
    assert data["resolution"] == "720p"
    assert printed["sha256"] == __import__("hashlib").sha256(out.read_bytes()).hexdigest()


def _story_file(tmp_path, text):
    p = tmp_path / "story.txt"
    p.write_text(text, encoding="utf-8")
    return p


def test_title_from_heading_line(scenes_300):
    assert scenes_300["title"] == "The Lantern Keeper of Wren Hollow"


# --- splitter edge cases -------------------------------------------------------


def test_split_sentences_keeps_abbreviations_simple_and_quotes():
    text = 'First one. "Second one!" Third... Fourth?'
    assert split_sentences(text) == ["First one.", '"Second one!"', "Third...", "Fourth?"]


def test_short_story_is_split_by_words_to_reach_scene_count():
    doc = plan_scenes("A short tale about a cat that sailed. It came home.", target_seconds=24, scene_seconds=8)
    assert len(doc["scenes"]) == 3
    assert all(s["text"] for s in doc["scenes"])


def test_very_short_story_is_split_into_word_chunks_up_to_scene_count():
    doc = plan_scenes("One single sentence only.", target_seconds=24, scene_seconds=8)
    assert len(doc["scenes"]) == 3
    assert all(s["text"] for s in doc["scenes"])
    validate_scenes(doc)
    doc1 = plan_scenes("Only.", target_seconds=24, scene_seconds=8)
    assert len(doc1["scenes"]) == 1
    validate_scenes(doc1)


def test_empty_story_rejected():
    with pytest.raises(SchemaError):
        plan_scenes("   ", target_seconds=24)


def test_validate_scenes_catches_continuity_break(scenes_300):
    bad = json.loads(json.dumps(scenes_300))
    bad["scenes"][2]["prev_scene_tail"] = "wrong tail"
    with pytest.raises(SchemaError, match="prev_scene_tail"):
        validate_scenes(bad)


def test_validate_scenes_catches_missing_fields(scenes_300):
    bad = json.loads(json.dumps(scenes_300))
    del bad["scenes"][0]["prompt"]
    with pytest.raises(SchemaError, match="prompt"):
        validate_scenes(bad)
    bad2 = json.loads(json.dumps(scenes_300))
    bad2["scenes"][1]["index"] = 99
    with pytest.raises(SchemaError, match="index"):
        validate_scenes(bad2)


# --- optional LLM planner (off by default) ------------------------------------


def test_llm_planner_disabled_by_default(cfg):
    assert cfg.llm.enabled is False


def test_llm_planner_parses_openai_compatible_response():
    n = 4
    payload = {
        "title": "LLM Title",
        "scenes": [{"text": f"Sentence number {i}.", "visual_prompt": f"Shot {i}"} for i in range(1, n + 1)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content)
        assert body["model"] == "llama3.1"
        assert "STORY:" in body["messages"][1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    cfg = Config(target_seconds=32, scene_seconds=8)
    cfg.llm.enabled = True
    client = httpx.Client(transport=httpx.MockTransport(handler))
    data, warnings = plan_scenes_llm("Ignored story text.", cfg, client=client, env={})
    assert warnings == []
    assert data["title"] == "LLM Title"
    assert data["planner"] == "llm"
    assert len(data["scenes"]) == 4
    assert all(s["prompt"].startswith(data["style_bible"]) for s in data["scenes"])
    validate_scenes(data)


def test_llm_planner_falls_back_to_deterministic_on_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="model loading")

    cfg = Config(target_seconds=16, scene_seconds=8)
    cfg.llm.enabled = True
    client = httpx.Client(transport=httpx.MockTransport(handler))
    data, warnings = plan_scenes_llm("One two three. Four five six. Seven eight nine.", cfg, client=client, env={})
    assert data["planner"] == "deterministic_llm_fallback"
    assert len(data["scenes"]) == 2
    assert warnings and "llm planner failed" in warnings[0]


def test_llm_planner_sends_api_key_from_env_when_present():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(500)

    cfg = Config()
    cfg.llm.enabled = True
    cfg.llm.base_url = "http://ollama.local:11434/v1"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    plan_scenes_llm("A tale. With two sentences.", cfg, client=client, env={"OPENAI_API_KEY": "sk-test"})
    assert seen["auth"] == "Bearer sk-test"
