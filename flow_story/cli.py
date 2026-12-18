"""flow-story CLI: doctor | plan | login | status | generate | assemble | run."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .assemble import assemble_video, compute_timeline, volumedetect
from .config import Config, apply_cli_overrides, load_config
from .doctor import print_doctor
from .driver import GFlowCliDriver, MockDriver
from .errors import ConfigError, FlowStoryError, SchemaError
from .generator import run_generation
from .music import resolve_music
from .planner import plan_scenes, plan_scenes_llm, scenes_summary, validate_scenes, write_scenes
from .pool import Account, AccountPool, load_accounts
from .subs import build_cues, validate_cues, write_srt, write_vtt
from .tts import PiperEngine, default_voices_dir, select_engine, synthesize_all
from .utils import probe_duration, probe_streams, sha256_file

MOCK_ACCOUNTS = 20


# --------------------------------------------------------------------------- helpers


def _load_cfg(args: argparse.Namespace) -> Config:
    cfg = load_config(getattr(args, "config", None))
    overrides: dict[str, Any] = {}
    for key in ("model", "resolution", "scene_seconds", "target_seconds", "concurrency", "align_mode", "voice"):
        val = getattr(args, key, None)
        if val is not None:
            overrides[key] = val
    if getattr(args, "llm", False):
        cfg.llm.enabled = True
    return apply_cli_overrides(cfg, **overrides)


def _mock_accounts() -> list[Account]:
    # subscriber=True so the mock dry-run is deterministic at any UTC hour (the peak-hour
    # guard itself is verified by unit tests with a fake clock).
    return [Account(name=f"mock{i:02d}", email=f"mock{i:02d}@example.invalid", subscriber=True) for i in range(1, MOCK_ACCOUNTS + 1)]


def _accounts_for(args: argparse.Namespace) -> list[Account]:
    path = getattr(args, "accounts", None)
    if path:
        return load_accounts(path)
    if getattr(args, "dry_run", False):
        return _mock_accounts()
    default = Path("accounts.yaml")
    if default.is_file():
        return load_accounts(default)
    raise FlowStoryError(
        "no accounts file: copy accounts.example.yaml to accounts.yaml (gitignored) or pass --accounts"
    )


def _configure_logging(verbose: bool) -> None:
    if verbose:
        os.environ.setdefault("FLOW_STORY_VERBOSE", "1")


def _log(msg: str) -> None:
    """Progress/diagnostic logs go to STDERR so stdout stays machine-readable (JSON)."""
    print(msg, file=sys.stderr, flush=True)


def _load_scenes(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise FlowStoryError(f"scenes file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    validate_scenes(data)
    return data


def _make_pool(workdir: Path, accounts: list[Account], cfg: Config) -> AccountPool:
    return AccountPool(
        workdir / "pool.sqlite",
        accounts,
        cfg.credits_per_clip,
        peak_guard=cfg.peak_guard,
        peak_hours_utc=cfg.peak_hours_utc,
        clock=time.time,
    )


def _make_tts(args: argparse.Namespace, cfg: Config):
    if getattr(args, "dry_run", False):
        # dry-run never touches the network: always the offline Piper voice
        return PiperEngine(cfg.voice, default_voices_dir())
    return select_engine(cfg)


def _finish_media(args: argparse.Namespace, cfg: Config, scenes_doc: dict[str, Any], workdir: Path, out: Path) -> dict[str, Any]:
    """Shared tail of `run` and `assemble`: TTS -> cues -> SRT/VTT -> ffmpeg -> report."""
    manifest_path = workdir / "manifest.json"
    if not manifest_path.is_file():
        raise FlowStoryError(f"manifest not found: {manifest_path} (run generate first)")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    clips = manifest["clips"]
    by_scene = {c["scene_id"]: c for c in clips}
    missing = [s["id"] for s in scenes_doc["scenes"] if s["id"] not in by_scene]
    if missing:
        raise FlowStoryError(f"manifest is missing clips for: {', '.join(missing)}")

    engine = _make_tts(args, cfg)
    segments = synthesize_all(
        scenes_doc["scenes"], engine, work_dir=workdir / "tts" / "segments", cache_dir=workdir / "tts" / "cache", log=_log
    )
    timeline = compute_timeline(clips, segments)
    cues, backend = build_cues(segments, timeline.offsets, mode=cfg.align_mode, log=_log)
    validate_cues(cues, timeline.total, scenes=scenes_doc["scenes"])
    srt_path = workdir / "subtitles.srt"
    vtt_path = workdir / "subtitles.vtt"
    write_srt(cues, srt_path)
    write_vtt(cues, vtt_path)

    result = assemble_video(
        scenes_doc,
        clips,
        segments,
        timeline,
        srt_path,
        out,
        cfg=cfg,
        music_path=getattr(args, "music", None),
        work_dir=workdir,
        log=_log,
    )
    final_tracks = {
        "narration": volumedetect(result.narration_path),
        "final": volumedetect(result.out_path),
    }
    report: dict[str, Any] = {
        "status": "complete",
        "dry_run": bool(getattr(args, "dry_run", False)),
        "output": result.out_path,
        "sha256": result.sha256,
        "size_bytes": result.size_bytes,
        "scenes": scenes_summary(scenes_doc),
        "generation": {
            "clips": len(clips),
            "planned_clip_seconds": round(sum(float(c["duration"]) for c in clips), 3),
            "per_account": manifest.get("per_account", {}),
        },
        "narration": {
            "engine": engine.name,
            "segments": len(segments),
            "total_seconds": round(sum(s.duration for s in segments), 3),
            "cached_segments": sum(1 for s in segments if s.cached),
        },
        "timeline": {
            "total_seconds": round(timeline.total, 3),
            "rule": "sum(max(clip_seconds, narration_seconds)) per scene",
        },
        "subtitles": {
            "backend": backend,
            "cues": len(cues),
            "srt": str(srt_path.resolve()),
            "vtt": str(vtt_path.resolve()),
            "mode": result.subtitles,
        },
        "audio": result.audio,
        "video": result.video,
        "ffprobe": {
            "format_duration": result.duration,
            "planned_duration": round(timeline.total, 3),
            "duration_delta_seconds": round(result.duration - timeline.total, 3),
            "streams": [
                {k: s.get(k) for k in ("index", "codec_type", "codec_name", "width", "height", "r_frame_rate", "sample_rate", "channels")}
                for s in probe_streams(result.out_path)
            ],
        },
        "volumedetect": final_tracks,
        "music": str(resolve_music(getattr(args, "music", None), workdir).resolve()),
    }
    report_path = workdir / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["report_path"] = str(report_path.resolve())
    return report


# --------------------------------------------------------------------------- commands


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    return print_doctor(cfg)


def _read_story(path: str) -> str:
    p = Path(path)
    if not p.is_file():
        raise FlowStoryError(f"story file not found: {p}")
    return p.read_text(encoding="utf-8")


def cmd_plan(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    story = _read_story(args.story)
    warnings: list[str] = []
    if cfg.llm.enabled:
        data, warnings = plan_scenes_llm(story, cfg)
    else:
        data = plan_scenes(story, target_seconds=cfg.target_seconds, scene_seconds=cfg.scene_seconds)
    data["model"] = cfg.model
    data["resolution"] = cfg.resolution
    out = Path(args.out)
    write_scenes(data, str(out))
    summary = scenes_summary(data)
    summary["out"] = str(out.resolve())
    summary["sha256"] = sha256_file(out)
    summary["warnings"] = warnings
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    if getattr(args, "dry_run", False):
        # --dry-run: never open a browser or demand an accounts file; nothing to persist.
        _log(f"[login] dry-run: no browser opened, no session stored (mock profile {args.account!r})")
        return 0
    accounts = _accounts_for(args)
    match = [a for a in accounts if a.name == args.account]
    if not match:
        raise FlowStoryError(f"account {args.account!r} not found in accounts file")
    driver = GFlowCliDriver()
    _log(f"[login] launching headed gflow-cli login for profile {args.account!r} ...")
    driver.login_bootstrap(match[0])
    _log(f"[login] session stored by gflow-cli for profile {args.account!r}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    workdir = Path(args.workdir) if args.workdir else Path("work")
    accounts = _accounts_for(args)
    pool = _make_pool(workdir, accounts, cfg)
    refreshed = 0
    if args.refresh and not args.dry_run:
        driver = GFlowCliDriver()
        for acc in accounts:
            try:
                credits = driver.get_credits(acc)
                pool.set_balance(acc.name, credits)
                refreshed += 1
            except FlowStoryError as exc:
                _log(f"[status] {acc.name}: {exc}")
    snapshot = pool.snapshot()
    print(
        json.dumps(
            {
                "state_db": str((workdir / "pool.sqlite").resolve()),
                "cost_per_clip": cfg.credits_per_clip,
                "peak_guard": cfg.peak_guard,
                "peak_hours_utc": list(cfg.peak_hours_utc),
                "refreshed_from_live": refreshed,
                "accounts": snapshot,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    pool.close()
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    workdir = Path(args.workdir) if args.workdir else Path("work")
    workdir.mkdir(parents=True, exist_ok=True)
    plan_path = Path(args.plan) if args.plan else workdir / "scenes.json"
    scenes_doc = _load_scenes(plan_path)
    # keep a copy of the plan inside the workdir so a later `assemble`/`run` finds it
    work_plan = workdir / "scenes.json"
    if plan_path.resolve() != work_plan.resolve():
        write_scenes(scenes_doc, str(work_plan))
        _log(f"[generate] copied plan {plan_path} -> {work_plan}")
    accounts = _accounts_for(args)
    pool = _make_pool(workdir, accounts, cfg)
    if args.dry_run:
        driver: Any = MockDriver(workdir / "mock", start_credits=50.0, cost_per_clip=cfg.credits_per_clip, width=cfg.width, height=cfg.height, fps=cfg.fps)
    else:
        driver = GFlowCliDriver()
    scenes = scenes_doc["scenes"]
    job_path = None
    if args.scenes and args.scenes.strip().lower() != "all":
        wanted = {s.strip() for s in args.scenes.split(",") if s.strip()}
        selected = [s for s in scenes if s["id"] in wanted or str(s["index"] + 1) in wanted]
        if not selected:
            raise FlowStoryError(f"--scenes {args.scenes!r} matched no scenes")
        scenes_doc = {**scenes_doc, "scenes": selected}
        job_path = workdir / f"job_selected_{'_'.join(s['id'] for s in selected)}.json"
    result = run_generation(
        scenes_doc,
        driver,
        pool,
        workdir,
        cost=cfg.credits_per_clip,
        concurrency=cfg.concurrency,
        log=_log,
        job_path=job_path,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    pool.close()
    return 0 if result.status == "complete" else (3 if result.status == "paused_waiting_for_credits" else 1)


def cmd_assemble(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    workdir = Path(args.workdir) if args.workdir else Path("work")
    scenes_doc = _load_scenes(args.scenes if args.scenes else workdir / "scenes.json")
    out = Path(args.out)
    report = _finish_media(args, cfg, scenes_doc, workdir, out)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    out = Path(args.out)
    workdir = Path(args.workdir) if args.workdir else out.parent / "work"
    workdir.mkdir(parents=True, exist_ok=True)
    if args.dry_run and not args.resume:
        for stale in ("pool.sqlite", "job.json", "manifest.json", "report.json"):
            p = workdir / stale
            if p.exists():
                p.unlink()
        if (workdir / "mock").is_dir():
            shutil.rmtree(workdir / "mock")

    story = _read_story(args.story)
    warnings: list[str] = []
    if cfg.llm.enabled:
        scenes_doc, warnings = plan_scenes_llm(story, cfg)
    else:
        scenes_doc = plan_scenes(story, target_seconds=cfg.target_seconds, scene_seconds=cfg.scene_seconds)
    scenes_doc["model"] = cfg.model
    scenes_doc["resolution"] = cfg.resolution
    scenes_path = workdir / "scenes.json"
    write_scenes(scenes_doc, str(scenes_path))
    _log(f"[plan] {len(scenes_doc['scenes'])} scenes -> {scenes_path}")

    accounts = _accounts_for(args)
    pool = _make_pool(workdir, accounts, cfg)
    if args.dry_run:
        driver: Any = MockDriver(workdir / "mock", start_credits=50.0, cost_per_clip=cfg.credits_per_clip, width=cfg.width, height=cfg.height, fps=cfg.fps)
    else:
        driver = GFlowCliDriver()
    result = run_generation(
        scenes_doc, driver, pool, workdir, cost=cfg.credits_per_clip, concurrency=cfg.concurrency, log=_log
    )
    pool.close()
    if result.status != "complete":
        print(json.dumps({"status": result.status, "done": result.done, "total": result.total, "resume_at": result.resume_at, "reason": result.stop_reason}, ensure_ascii=False, indent=2))
        return 3 if result.status == "paused_waiting_for_credits" else 1

    report = _finish_media(args, cfg, scenes_doc, workdir, out)
    report["plan_warnings"] = warnings
    report["plan_path"] = str(scenes_path.resolve())
    report["resume_at"] = result.resume_at
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="flow-story", description="One story prompt -> narrated, music-backed, subtitled MP4 via Google Flow")
    parser.add_argument("--version", action="version", version=f"flow-story {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", default=None, help="YAML config file (see config.example.yaml)")
        p.add_argument("--model", default=None, help="veo-3.1-lite (default) | omni-flash-1.2")
        p.add_argument("--resolution", default=None, help="720p (default) | 360p")
        p.add_argument("--scene-seconds", dest="scene_seconds", type=int, default=None)
        p.add_argument("--target-seconds", dest="target_seconds", type=int, default=None)
        p.add_argument("--concurrency", type=int, default=None)

    p = sub.add_parser("doctor", help="check python/ffmpeg/piper and optional tools")
    common(p)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("plan", help="story -> scenes.json")
    p.add_argument("--story", required=True)
    p.add_argument("--out", default="scenes.json")
    p.add_argument("--llm", action="store_true", help="use the optional OpenAI-compatible LLM planner")
    common(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("login", help="headed login bootstrap for one account (live only)")
    p.add_argument("--account", required=True)
    p.add_argument("--accounts", default=None)
    p.add_argument("--dry-run", action="store_true", help="no-op: no browser, no accounts file, prints a mock-session message")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("status", help="show pool state and credit balances")
    p.add_argument("--accounts", default=None)
    p.add_argument("--workdir", default=None)
    p.add_argument("--refresh", action="store_true", help="read live balances via the gflow-cli driver")
    p.add_argument("--dry-run", action="store_true")
    common(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("generate", help="generate (or resume) clips for the planned scenes")
    p.add_argument("--plan", default=None, help="scenes.json (default: <workdir>/scenes.json)")
    p.add_argument("--scenes", default="all", help="scene selection: 'all', '1', '1,3' (1-based indexes or scene ids)")
    p.add_argument("--accounts", default=None)
    p.add_argument("--workdir", default=None)
    p.add_argument("--dry-run", action="store_true", help="use MockDriver (no browser, no network)")
    common(p)
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("assemble", help="TTS + subtitles + music + ffmpeg for already generated clips")
    p.add_argument("--scenes", default=None, help="scenes.json (default: <workdir>/scenes.json)")
    p.add_argument("--workdir", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--music", default=None, help="licence-clean music file (default: bundled CC0 pad)")
    p.add_argument("--align-mode", dest="align_mode", default=None, choices=["auto", "whisper", "proportional"])
    p.add_argument("--dry-run", action="store_true", help="force offline Piper narration")
    common(p)
    p.set_defaults(func=cmd_assemble)

    p = sub.add_parser("run", help="full pipeline: plan -> generate -> TTS -> subtitles -> assemble")
    p.add_argument("--story", required=True)
    p.add_argument("--out", default="out/final.mp4")
    p.add_argument("--workdir", default=None)
    p.add_argument("--accounts", default=None)
    p.add_argument("--music", default=None)
    p.add_argument("--llm", action="store_true", help="use the optional LLM planner")
    p.add_argument("--align-mode", dest="align_mode", default=None, choices=["auto", "whisper", "proportional"])
    p.add_argument("--voice", default=None)
    p.add_argument("--dry-run", action="store_true", help="MockDriver + offline Piper (no browser, no network)")
    p.add_argument("--resume", action="store_true", help="dry-run: keep existing mock state instead of starting fresh")
    common(p)
    p.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"error: config: {exc}", file=sys.stderr)
        return 2
    except SchemaError as exc:
        print(f"error: schema: {exc}", file=sys.stderr)
        return 2
    except FlowStoryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
