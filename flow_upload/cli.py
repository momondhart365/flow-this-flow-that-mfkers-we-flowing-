"""flow-upload CLI: doctor | auth | prepare | thumbnail | metadata | upload | schedule | run-queue | status | queue.

Stdout carries ONLY JSON results; progress/diagnostic logs go to stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import __version__
from .auth.flows import authenticate
from .auth.store import TokenStore, token_store_platform
from .config import UploaderConfig, load_uploader_config
from .doctor import collect_doctor
from .errors import AuthError, ConfigurationError, MediaError, UploadError, ValidationError
from .limits import LIMITS, PLATFORMS, quota_table, validate
from .media import prepare
from .metadata import build_metadata, refine_metadata_llm, render
from .platforms import make_uploader, parse_platforms
from .platforms.base import PublishRequest
from .queue import JobStore
from .scheduler import publish_now, run_queue
from .thumbnail import make_thumbnails


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _out_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False))


def _parse_when(value: str | None) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    iso = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ConfigurationError(f"--at must be an ISO-8601 timestamp (e.g. 2026-12-20T18:00:00Z) or epoch seconds, got {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_cfg(args: argparse.Namespace) -> UploaderConfig:
    return load_uploader_config(getattr(args, "config", None))


def _profiles_by_store_platform(cfg: UploaderConfig) -> dict[str, list[str]]:
    return {
        "youtube": cfg.profile_names("youtube"),
        "meta": cfg.profile_names("facebook"),
        "tiktok": cfg.profile_names("tiktok"),
    }


def _store(cfg: UploaderConfig) -> TokenStore:
    return TokenStore(cfg.tokens_path())


# --------------------------------------------------------------------------- doctor


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _store(cfg)
    code, data, lines = collect_doctor(cfg, store)
    if args.json:
        _out_json(data)
    else:
        for line in lines:
            print(line)
    return code


# --------------------------------------------------------------------------- auth


def cmd_auth(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _store(cfg)
    target = str(args.target).strip().lower()
    if target == "status":
        rows = store.status(_profiles_by_store_platform(cfg))
        _out_json({"tokens_dir": str(store.dir), "profiles": rows})
        return 0
    if target == "meta":
        target = "facebook"
    if target not in PLATFORMS:
        raise ConfigurationError(f"unknown auth target {args.target!r}; use one of {', '.join(PLATFORMS)} or 'status'")
    store_platform = "facebook" if target in ("facebook", "instagram") else target
    profile = cfg.resolve_profile(store_platform, args.profile)
    manual_flag: bool | None = True if (args.manual or args.no_browser) else None
    tokens = authenticate(
        target,
        cfg,
        profile,
        manual=manual_flag,
        redirect_url=args.redirect_url,
        stdin=input,
        stdout=lambda m: print(m, flush=True),  # interactive instructions go to stdout (not JSON mode)
        env=None,
    )
    path = store.save(tokens)
    _out_json(
        {
            "platform": target,
            "store_platform": token_store_platform(target),
            "profile": profile,
            "stored": True,
            "token_file": str(path),
            "status": tokens.status_dict(),
        }
    )
    return 0


# --------------------------------------------------------------------------- metadata / thumbnail / prepare


def _render_all(cfg: UploaderConfig, platforms: list[str], meta: Any, *, privacy: str | None = None, part_index: int = 1, part_count: int = 1) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in platforms:
        r = render(p, meta, cfg, privacy=privacy, part_index=part_index, part_count=part_count)
        out[p] = r.to_dict()
    return out


def cmd_metadata(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    if args.llm:
        cfg.llm.enabled = True
    platforms = parse_platforms(args.platforms)
    meta = build_metadata(
        args.video,
        title=args.title,
        description=args.description,
        tags=args.tags,
        hashtags=args.hashtags,
        source_dir=args.source_dir,
        cfg=cfg,
    )
    warnings: list[str] = []
    if cfg.llm.enabled:
        meta, warnings = refine_metadata_llm(meta, cfg, platform=platforms[0])
    doc = {
        "video": str(Path(args.video).resolve()),
        "metadata": {"title": meta.title, "description": meta.description, "tags": meta.tags, "hashtags": meta.hashtags, "source": meta.source},
        "platforms": _render_all(cfg, platforms, meta, privacy=args.privacy),
        "warnings": warnings,
    }
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        doc["out"] = str(out.resolve())
    _out_json(doc)
    return 0


def cmd_thumbnail(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    video = Path(args.video)
    workdir = Path(args.out_dir) if args.out_dir else Path("upload-out") / video.stem / "thumbnails"
    thumbs = make_thumbnails(video, workdir, at=args.at, custom=args.thumbnail)
    doc = thumbs.to_dict()
    from .media import probe

    for key in ("youtube", "vertical"):
        p = probe(thumbs.__dict__[key])
        doc[f"{key}_size"] = [p.width, p.height]
    _out_json(doc)
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    platforms = parse_platforms(args.platforms)
    video = Path(args.video)
    workdir = Path(args.out_dir) if args.out_dir else Path("upload-out") / video.stem
    longform = bool(args.longform or args.no_split or cfg.shortform.longform)
    manifest = prepare(
        video,
        workdir / "prepared",
        platforms,
        cfg,
        vertical=args.vertical,
        longform=longform,
        boundaries=None,
        force=True,
    )
    _out_json(
        {
            "video": str(video.resolve()),
            "prepared_dir": manifest["out_dir"],
            "rendition": manifest["rendition"],
            "source": manifest["source"],
            "platforms": {
                p: {
                    "parts": [
                        {"part": x["part"], "part_count": x["part_count"], "path": x["path"], "duration": x["duration"], "size_bytes": x["size_bytes"]}
                        for x in d["parts"]
                    ],
                    "passthrough": d["passthrough"],
                    "max_duration": d["max_duration"],
                    "validation": "pass" if not d["validation"] else "fail",
                    "violations": d["validation"],
                }
                for p, d in manifest["platforms"].items()
            },
        }
    )
    return 0


# --------------------------------------------------------------------------- upload / schedule


def _build_entries(args: argparse.Namespace, cfg: UploaderConfig, platforms: list[str], *, at_ts: float | None, dry_run: bool) -> dict[str, Any]:
    video = Path(args.video)
    if not video.is_file():
        raise MediaError(f"video not found: {video}")
    workdir = Path(args.out_dir) if args.out_dir else Path("upload-out") / video.stem
    longform = bool(args.longform or args.no_split or cfg.shortform.longform)
    _log(f"[prepare] probing + preparing {video.name} for {', '.join(platforms)} ...")
    prep = prepare(video, workdir / "prepared", platforms, cfg, vertical=args.vertical, longform=longform)
    thumbs = make_thumbnails(video, workdir / "thumbnails", at=args.thumb_at, custom=args.thumbnail)
    meta = build_metadata(
        video, title=args.title, description=args.description, tags=args.tags, hashtags=args.hashtags, source_dir=args.source_dir, cfg=cfg
    )
    warnings: list[str] = []
    if cfg.llm.enabled:
        meta, warnings = refine_metadata_llm(meta, cfg, platform=platforms[0])
    pairs: list[tuple[PublishRequest, dict[str, Any]]] = []
    for p in platforms:
        store_platform = "facebook" if p in ("facebook", "instagram") else p
        profile = cfg.resolve_profile(store_platform, args.profile)
        pdata = prep["platforms"][p]
        parts = pdata["parts"]
        dry_uploader = make_uploader(p, cfg, profile=profile, dry_run=True)  # never loads/uses a token
        for part in parts:
            rendered = render(
                p,
                meta,
                cfg,
                privacy=args.privacy,
                part_index=part["part"],
                part_count=part["part_count"],
                thumb_offset_ms=int(round(thumbs.at_seconds * 1000)) if p == "instagram" else None,
            )
            probe_ns = SimpleNamespace(**part["probe"])
            violations = [v.to_dict() for v in validate(p, probe_ns, rendered, longform=longform)]
            req = PublishRequest(
                platform=p,
                profile=profile,
                part_index=part["part"],
                part_count=part["part_count"],
                video_path=part["path"],
                title=rendered.title,
                description=rendered.description,
                tags=rendered.tags,
                hashtags=rendered.hashtags,
                caption=rendered.caption,
                privacy=rendered.privacy,
                thumbnail_path=(thumbs.youtube if p == "youtube" else thumbs.vertical),
                scheduled_at=at_ts,
                ai_disclosure=rendered.ai_disclosure,
                longform=longform,
                thumb_offset_ms=rendered.thumb_offset_ms,
            )
            entry: dict[str, Any] = {
                "platform": p,
                "profile": profile,
                "part": part["part"],
                "part_count": part["part_count"],
                "part_duration_seconds": part["duration"],
                "title": rendered.title,
                "description": rendered.description,
                "tags": rendered.tags,
                "hashtags": rendered.hashtags,
                "caption": rendered.caption,
                "privacy": rendered.privacy,
                "ai_disclosure": rendered.ai_disclosure,
                "thumbnail_path": req.thumbnail_path,
                "parts": [x["path"] for x in parts],
                "rendition": prep["rendition"],
                "rendition_mode": "passthrough" if pdata["passthrough"] else prep["rendition"]["mode"],
                "validation": "pass" if not violations else "fail",
                "violations": violations,
                "notes": rendered.notes,
                "scheduled_at": at_ts,
                "scheduled_at_iso": _iso(at_ts),
                "dry_run_plan": dry_uploader.dry_run_plan(req) if dry_run else None,
            }
            entry["dry_run_plan"].pop("scheduled_publish_at", None) if entry["dry_run_plan"] else None
            if entry["dry_run_plan"] is not None:
                entry["dry_run_plan"]["scheduled_at_iso"] = _iso(at_ts)
            pairs.append((req, entry))
        dry_uploader.close()
    return {
        "video": str(video.resolve()),
        "workdir": str(workdir.resolve()),
        "prep": prep,
        "thumbs": thumbs,
        "meta": meta,
        "warnings": warnings,
        "pairs": pairs,
        "longform": longform,
    }


def _do_upload(args: argparse.Namespace, *, scheduled_only: bool = False) -> int:
    cfg = _load_cfg(args)
    platforms = parse_platforms(args.platforms)
    at_ts = _parse_when(args.at)
    if scheduled_only and at_ts is None:
        raise ConfigurationError("`schedule` requires --at <ISO-8601 timestamp>")
    ctx = _build_entries(args, cfg, platforms, at_ts=at_ts, dry_run=bool(args.dry_run))
    pairs = ctx["pairs"]
    entries = [e for _, e in pairs]
    validation_ok = all(e["validation"] == "pass" for e in entries)

    if args.dry_run:
        _out_json(
            {
                "dry_run": True,
                "video": ctx["video"],
                "workdir": ctx["workdir"],
                "metadata": {
                    "title": ctx["meta"].title,
                    "description": ctx["meta"].description,
                    "tags": ctx["meta"].tags,
                    "hashtags": ctx["meta"].hashtags,
                    "source": ctx["meta"].source,
                },
                "rendition": ctx["prep"]["rendition"],
                "thumbnail": ctx["thumbs"].to_dict(),
                "scheduled_at_iso": _iso(at_ts),
                "validation": "pass" if validation_ok else "fail",
                "warnings": ctx["warnings"],
                "parts": [
                    {
                        "platform": e["platform"],
                        "part": e["part"],
                        "part_count": e["part_count"],
                        "path": e["parts"][e["part"] - 1],
                        "duration_seconds": e["part_duration_seconds"],
                        "rendition_mode": e["rendition_mode"],
                        "validation": e["validation"],
                        "violations": e["violations"],
                    }
                    for e in entries
                ],
                "entries": [
                    {k: e[k] for k in ("platform", "profile", "part", "part_count", "title", "description", "tags", "hashtags", "caption", "privacy", "ai_disclosure", "thumbnail_path", "parts", "rendition", "rendition_mode", "validation", "violations", "notes", "scheduled_at_iso", "dry_run_plan")}
                    for e in entries
                ],
            }
        )
        return 0 if validation_ok else 1

    if not validation_ok:
        bad = [e for e in entries if e["validation"] != "pass"]
        raise ValidationError("metadata/video validation failed: " + "; ".join(f"{b['platform']}: {v['message']}" for b in bad for v in b["violations"]))

    store = _store(cfg)
    at_ts = None if args.now else at_ts
    if at_ts is not None:
        js = JobStore(cfg.state_path())
        scheduled: list[dict[str, Any]] = []
        try:
            for req, entry in pairs:
                job, created = js.enqueue(
                    platform=req.platform,
                    profile=req.profile,
                    video=req.video_path,
                    payload=req.to_json(),
                    scheduled_at=at_ts,
                    max_attempts=cfg.queue.max_attempts,
                    part_index=req.part_index,
                    part_count=req.part_count,
                    title=req.title,
                )
                scheduled.append(
                    {
                        "job_id": job.id,
                        "platform": job.platform,
                        "profile": job.profile,
                        "part": job.part_index,
                        "state": job.state,
                        "scheduled_at": job.scheduled_at,
                        "scheduled_at_iso": _iso(job.scheduled_at),
                        "created": created,
                    }
                )
        finally:
            js.close()
        _out_json({"scheduled": scheduled, "workdir": ctx["workdir"], "state_db": str(cfg.state_path()), "privacy": cfg.privacy})
        return 0

    # immediate publish
    results: list[dict[str, Any]] = []
    any_fail = False
    for req, entry in pairs:
        uploader = None
        base = {k: entry[k] for k in ("platform", "profile", "part", "part_count", "title", "privacy", "thumbnail_path")}
        try:
            uploader = make_uploader(req.platform, cfg, profile=req.profile, store=store, refresh=True)
            res = publish_now(uploader, req, poll_interval=cfg.queue.poll_interval_seconds, log=_log)
            base.update({"status": res.state, "remote_id": res.remote_id, "url": res.url, "detail": res.detail})
            if res.state != "published":
                any_fail = True
        except AuthError as exc:
            any_fail = True
            base.update({"status": "needs_auth", "error": str(exc), "remediation": exc.remediation})
        except UploadError as exc:
            any_fail = True
            base.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if uploader is not None:
                uploader.close()
        results.append(base)
    _out_json({"published": sum(1 for r in results if r["status"] == "published"), "results": results, "workdir": ctx["workdir"]})
    return 1 if any_fail else 0


def cmd_upload(args: argparse.Namespace) -> int:
    return _do_upload(args, scheduled_only=False)


def cmd_schedule(args: argparse.Namespace) -> int:
    return _do_upload(args, scheduled_only=True)


# --------------------------------------------------------------------------- queue


def cmd_run_queue(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _store(cfg)
    js = JobStore(cfg.state_path())
    try:
        now_ts = _parse_when(args.now) if args.now else time.time()
        # Only jobs that are DUE right now may be touched: a job scheduled in the future
        # must stay `pending` even if the platform has no token yet.
        due = [
            j
            for j in js.list()
            if (
                j.state == "pending"
                and (j.scheduled_at is None or j.scheduled_at <= now_ts)
                and (j.next_attempt_at is None or j.next_attempt_at <= now_ts)
            )
            or (j.state == "processing" and (j.next_attempt_at is None or j.next_attempt_at <= now_ts))
            or (j.state == "running" and j.updated_at <= now_ts - 3600.0)
        ]
        active_platforms = sorted({j.platform for j in due})
        uploaders: dict[str, Any] = {}
        for p in active_platforms:
            try:
                uploaders[p] = make_uploader(p, cfg, store=store, refresh=True)
            except AuthError as exc:
                for job in due:
                    if job.platform == p and job.state in ("pending", "processing", "running"):
                        js.mark_needs_auth(job.id, f"AuthError: {exc}")
                        _log(f"[queue] job {job.id} ({p}) needs auth: {exc}")
                _log(f"[queue] {p}: {exc} — {exc.remediation}")
        try:
            summary = run_queue(js, uploaders, cfg, now=now_ts, log=_log)
        finally:
            for u in uploaders.values():
                try:
                    u.close()
                except Exception:  # noqa: BLE001
                    pass
        payload = summary.to_dict()
        payload.update({"now": now_ts, "now_iso": _iso(now_ts), "state_db": str(cfg.state_path()), "counts": js.counts()})
        _out_json(payload)
        return 0 if summary.failed == 0 else 1
    finally:
        js.close()


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _store(cfg)
    js = JobStore(cfg.state_path())
    try:
        jobs = js.list()
        pending = [j for j in jobs if j.state == "pending"]
        next_at = min((j.scheduled_at or j.next_attempt_at or 0.0 for j in pending), default=None)
        out = {
            "state_db": str(cfg.state_path()),
            "queue": {
                "counts": js.counts(),
                "total": len(jobs),
                "next_scheduled_at": next_at,
                "next_scheduled_at_iso": _iso(next_at) if next_at else None,
                "jobs": [_job_summary(j) for j in jobs[-20:]],
            },
            "tokens": store.status(_profiles_by_store_platform(cfg)),
            "quota_table": quota_table(),
        }
    finally:
        js.close()
    _out_json(out)
    return 0


def _job_summary(j: Any) -> dict[str, Any]:
    return {
        "id": j.id,
        "platform": j.platform,
        "profile": j.profile,
        "part": f"{j.part_index}/{j.part_count}",
        "state": j.state,
        "scheduled_at": j.scheduled_at,
        "scheduled_at_iso": _iso(j.scheduled_at),
        "attempts": j.attempts,
        "max_attempts": j.max_attempts,
        "remote_id": j.remote_id,
        "url": j.url,
        "error": j.error,
        "next_attempt_at": j.next_attempt_at,
        "published_at": j.published_at,
        "video": Path(j.video).name,
    }


def cmd_queue(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    js = JobStore(cfg.state_path())
    try:
        action = args.action
        if action == "list":
            jobs = js.list(state=args.state, platform=args.platform)
            _out_json({"counts": js.counts(), "jobs": [_job_summary(j) for j in jobs]})
            return 0
        if action == "cancel":
            job = js.cancel(int(args.id))
            _out_json({"cancelled": _job_summary(job)})
            return 0
        if action == "retry":
            job = js.requeue(int(args.id))
            _out_json({"requeued": _job_summary(job)})
            return 0
        raise ConfigurationError(f"unknown queue action: {action}")
    finally:
        js.close()


# --------------------------------------------------------------------------- parser


def _add_upload_args(p: argparse.ArgumentParser, *, require_at: bool = False) -> None:
    p.add_argument("--video", required=True, help="video file (MP4/MOV)")
    p.add_argument("--platforms", default="all", help="all | youtube,facebook,instagram,tiktok")
    p.add_argument("--profile", default=None, help="profile name (default: 'default' or config profile)")
    p.add_argument("--title", default=None)
    p.add_argument("--description", default=None)
    p.add_argument("--tags", default=None, help="comma-separated tags (YouTube)")
    p.add_argument("--hashtags", default=None, help="comma-separated hashtags")
    p.add_argument("--thumbnail", default=None, help="custom thumbnail image (jpg/png)")
    p.add_argument("--thumb-at", dest="thumb_at", type=float, default=None, help="thumbnail frame time in seconds")
    p.add_argument("--at", default=None, required=require_at, help="publish at ISO-8601 time (scheduled job) or epoch seconds")
    p.add_argument("--now", action="store_true", help="publish immediately even if --at is given")
    p.add_argument("--privacy", default=None, choices=["public", "private", "unlisted"], help="override config privacy")
    p.add_argument("--longform", action="store_true", help="no vertical conversion/split; single file validated as long-form")
    p.add_argument("--no-split", dest="no_split", action="store_true", help="alias of --longform")
    p.add_argument("--vertical", default=None, choices=["crop", "pad-blur"], help="vertical rendition mode")
    p.add_argument("--source-dir", dest="source_dir", default=None, help="where to look for scenes.json / story.txt")
    p.add_argument("--out-dir", dest="out_dir", default=None, help="working dir for prepared parts/thumbnails (default upload-out/<stem>)")
    p.add_argument("--dry-run", action="store_true", help="no network, no tokens: prepare + metadata + thumbnail + validation + planned requests")
    p.add_argument("--config", default=None)
    p.add_argument("--llm", action="store_true", help="enable the optional OpenAI-compatible metadata refinement")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="flow-upload", description="Publish a finished MP4 to YouTube Shorts, Facebook Reels, TikTok and Instagram Reels via official APIs.")
    parser.add_argument("--version", action="version", version=f"flow-upload {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="check ffmpeg, config, credentials and token status (never prints secrets)")
    p.add_argument("--config", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("auth", help="OAuth login for a platform ('status' shows token state); supports headless copy-paste flow")
    p.add_argument("target", help="youtube | facebook | instagram | tiktok | status")
    p.add_argument("--profile", default=None)
    p.add_argument("--manual", "--no-browser", dest="manual", action="store_true", help="force the headless copy-paste redirect-URL flow (no local listener/browser)")
    p.add_argument("--redirect-url", dest="redirect_url", default=None, help="non-interactive: the full redirect URL (or bare code) to exchange")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_auth)

    p = sub.add_parser("prepare", help="make per-platform parts (9:16 vertical + split) and print the manifest")
    p.add_argument("--video", required=True)
    p.add_argument("--platforms", default="all")
    p.add_argument("--out-dir", dest="out_dir", default=None)
    p.add_argument("--vertical", default=None, choices=["crop", "pad-blur"])
    p.add_argument("--longform", action="store_true")
    p.add_argument("--no-split", dest="no_split", action="store_true")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser("thumbnail", help="grab a frame and build 1280x720 + 1080x1920 JPEG variants")
    p.add_argument("--video", required=True)
    p.add_argument("--at", type=float, default=None, help="frame time in seconds (default min(2 s, 10%%))")
    p.add_argument("--thumbnail", default=None, help="custom image instead of a grabbed frame")
    p.add_argument("--out-dir", dest="out_dir", default=None)
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_thumbnail)

    p = sub.add_parser("metadata", help="build deterministic metadata and render it per platform")
    p.add_argument("--video", required=True)
    p.add_argument("--platforms", default="all")
    p.add_argument("--title", default=None)
    p.add_argument("--description", default=None)
    p.add_argument("--tags", default=None)
    p.add_argument("--hashtags", default=None)
    p.add_argument("--privacy", default=None, choices=["public", "private", "unlisted"])
    p.add_argument("--source-dir", dest="source_dir", default=None)
    p.add_argument("--out", default=None, help="write metadata.json to this path")
    p.add_argument("--llm", action="store_true")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_metadata)

    p = sub.add_parser("upload", help="prepare + (dry-run | publish now | schedule at --at)")
    _add_upload_args(p)
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("schedule", help="enqueue scheduled publish jobs (same as upload --at T)")
    _add_upload_args(p, require_at=True)
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("run-queue", help="run due jobs once (for cron/systemd timer); safe to run every minute")
    p.add_argument("--once", action="store_true", help="process due jobs once and exit (the only mode; kept for cron readability)")
    p.add_argument("--now", default=None, help="override the clock (ISO-8601 or epoch) for tests/replays")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_run_queue)

    p = sub.add_parser("status", help="queue counts + token status + quota table (no secrets)")
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("queue", help="queue list | cancel ID | retry ID")
    p.add_argument("action", choices=["list", "cancel", "retry"])
    p.add_argument("id", nargs="?", default=None)
    p.add_argument("--state", default=None)
    p.add_argument("--platform", default=None)
    p.add_argument("--config", default=None)
    p.set_defaults(func=cmd_queue)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) == "queue" and args.action in ("cancel", "retry") and args.id is None:
        print("error: queue cancel/retry requires a job ID", file=sys.stderr)
        return 2
    try:
        return int(args.func(args))
    except ConfigurationError as exc:
        print(f"error: config: {exc}", file=sys.stderr)
        return 2
    except ValidationError as exc:
        print(f"error: validation: {exc}", file=sys.stderr)
        return 1
    except MediaError as exc:
        print(f"error: media: {exc}", file=sys.stderr)
        return 1
    except UploadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
