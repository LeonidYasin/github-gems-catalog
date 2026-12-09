"""Starlette SSR catalog, REST API, and SEO endpoints."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from catalog import __app_name__, __version__
from catalog.ai.gemma_analyzer import (
    AI_CATEGORIES,
    analyze_repository,
    probe_edgebridge,
)
from catalog.config import settings
from catalog.db.repo import CatalogDB
from catalog.ingest.backfill import run_one_random_backfill_slot
from catalog.ingest.gh_archive import fetch_gharchive_hour
from catalog.ingest.graphql_enricher import (
    LAST_RATE_LIMIT,
    enrich_batch,
    parse_github_repo_slug,
)
from catalog.web.i18n import SUPPORTED_LANGS, get_translations, resolve_lang

logger = logging.getLogger("catalog.sync")

TEMPLATES_DIR = Path(__file__).parent / "templates"
README_PATH = Path(__file__).resolve().parents[3] / "README.md"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def get_db(request: Request) -> CatalogDB:
    return request.app.state.db


async def _run_sync_once(db: CatalogDB, status: dict[str, Any]) -> None:
    """Fetch GH Archive / backfill candidates and enrich within hourly API quota cap."""
    import time

    status["state"] = "running"
    status["step_kind"] = "checking_queue"
    status["current_step"] = "checking_queue"
    status["batch_current"] = 0
    status["batch_total"] = settings.auto_sync_batches
    status["batch_size"] = settings.graphql_batch_size
    status["last_run_at"] = datetime.now(timezone.utc).isoformat()
    try:
        cal = await db.get_backfill_calendar()
        status["pending_slots"] = cal["summary"]["pending"]
        if settings.auto_sync_backfill and not status.get("next_archive"):
            status["next_archive"] = await db.peek_random_pending_slot()

        stats = await db.get_stats()
        queued_now = 0

        if stats["queue_size"] == 0:
            target_hour = datetime.now(timezone.utc) - timedelta(hours=3)
            archive_key = f"{target_hour:%Y-%m-%d}-{target_hour.hour}"
            status["step_kind"] = "downloading"
            status["current_archive"] = archive_key
            status["current_step"] = f"downloading {archive_key}"
            candidates = await fetch_gharchive_hour(target_hour)
            fresh_q = await db.enqueue_candidates(
                candidates, source="gharchive", ttl_days=settings.recheck_ttl_days
            )
            if fresh_q > 0:
                status["archive_queued"] = fresh_q
                status["archive_checked"] = 0
                queued_now += fresh_q
            elif settings.auto_sync_backfill:
                preferred = status.get("next_archive") or None
                status["current_archive"] = preferred or ""
                status["current_step"] = f"downloading {preferred or 'random archive'}"
                bf_res = await run_one_random_backfill_slot(
                    db, preferred_hour_key=preferred
                )
                if bf_res.get("hour_key"):
                    status["current_archive"] = bf_res["hour_key"]
                    bf_q = int(bf_res.get("candidates_queued") or 0)
                    status["archive_queued"] = bf_q
                    status["archive_checked"] = 0
                    queued_now += bf_q
                status["next_archive"] = await db.peek_random_pending_slot()
        elif not status.get("archive_queued"):
            status["current_archive"] = status.get("current_archive") or "resumed-queue"
            status["archive_queued"] = stats["queue_size"]
            status["archive_checked"] = 0

        saved = 0
        avg_sec = float(status.get("batch_avg_seconds") or 8.0)
        for batch_idx in range(1, settings.auto_sync_batches + 1):
            if status.get("paused"):
                status["state"] = "paused"
                status["step_kind"] = "paused"
                status["current_step"] = "paused"
                status["next_run_at"] = ""
                break
            if LAST_RATE_LIMIT["used_pct"] >= settings.api_max_hourly_usage_pct:
                status["state"] = "quota_cap"
                status["step_kind"] = "quota_cap"
                status["current_step"] = "hourly_quota_cap"
                status["next_run_at"] = ""
                break
            slugs = await db.pop_candidates(limit=settings.graphql_batch_size)
            if not slugs:
                break
            status["step_kind"] = "enriching"
            status["batch_current"] = batch_idx
            status["batch_total"] = settings.auto_sync_batches
            status["batch_size"] = len(slugs)
            status["current_step"] = f"enriching batch {batch_idx}/{settings.auto_sync_batches} ({len(slugs)} repos)"
            remaining_batches = settings.auto_sync_batches - batch_idx + 1
            eta_dt = datetime.now(timezone.utc) + timedelta(
                seconds=remaining_batches * (avg_sec + settings.auto_sync_batch_pause_seconds)
            )
            status["next_run_at"] = eta_dt.isoformat()

            t0 = time.monotonic()
            records = await enrich_batch(slugs, token=settings.github_token)
            elapsed_batch = max(0.5, time.monotonic() - t0)
            avg_sec = round(avg_sec * 0.6 + elapsed_batch * 0.4, 2)
            status["batch_avg_seconds"] = avg_sec

            await db.mark_checked(slugs)
            status["archive_checked"] = int(status.get("archive_checked", 0)) + len(slugs)
            for rec in records:
                if rec.quality_score >= settings.min_quality_score:
                    await db.upsert_repository(rec)
                    saved += 1
            status["last_saved"] = saved
            status["rate_limit"] = dict(LAST_RATE_LIMIT)
            if LAST_RATE_LIMIT["used_pct"] >= settings.api_max_hourly_usage_pct:
                status["state"] = "quota_cap"
                status["step_kind"] = "quota_cap"
                status["current_step"] = "hourly_quota_cap"
                break
            if settings.auto_sync_batch_pause_seconds > 0:
                await asyncio.sleep(settings.auto_sync_batch_pause_seconds)

        if status.get("paused"):
            status["state"] = "paused"
            status["step_kind"] = "paused"
            status["current_step"] = "paused"
        elif status["state"] != "quota_cap":
            status["state"] = "idle"
            status["step_kind"] = "waiting"
            status["current_step"] = "waiting_next_cycle"
        cal = await db.get_backfill_calendar()
        status["pending_slots"] = cal["summary"]["pending"]
        if settings.auto_sync_backfill:
            status["next_archive"] = await db.peek_random_pending_slot()
        status["last_error"] = ""
        status["last_queued"] = queued_now
        status["last_saved"] = saved
        status["rate_limit"] = dict(LAST_RATE_LIMIT)
    except Exception as exc:
        logger.warning("Auto-sync cycle failed: %s", exc)
        status["state"] = "error"
        status["step_kind"] = "error"
        status["current_step"] = "error"
        status["last_error"] = str(exc)
        status["rate_limit"] = dict(LAST_RATE_LIMIT)


async def _wait_or_wake(event: asyncio.Event, timeout: float | None = None) -> None:
    event.clear()
    if timeout is None:
        await event.wait()
        return
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


async def _auto_sync_loop(
    db: CatalogDB, status: dict[str, Any], wake_event: asyncio.Event
) -> None:
    while True:
        if status.get("paused"):
            status["state"] = "paused"
            status["step_kind"] = "paused"
            status["current_step"] = "paused"
            status["next_run_at"] = ""
            await _wait_or_wake(wake_event)
            continue

        await _run_sync_once(db, status)
        if status.get("paused"):
            continue
        if status.get("state") == "quota_cap":
            delay = 300
        elif (await db.get_stats())["queue_size"] > 0 or status.get("pending_slots", 0) > 0:
            delay = 2
        else:
            delay = max(30, settings.auto_sync_interval_seconds)
        next_dt = datetime.now(timezone.utc) + timedelta(seconds=delay)
        status["next_run_at"] = next_dt.isoformat()
        await _wait_or_wake(wake_event, timeout=delay)


async def _ai_analyzer_loop(
    db: CatalogDB, ai_status: dict[str, Any], wake_event: asyncio.Event
) -> None:
    """Continuously enrich repos using local EdgeBridge AI (Gemma 4) when online."""
    while True:
        try:
            if ai_status.get("paused"):
                ai_status["state"] = "paused"
                ai_status["current_repo"] = ""
                await _wait_or_wake(wake_event)
                continue

            ready, model_id, engine_info = await probe_edgebridge(
                settings.ai_base_url, settings.ai_api_key, settings.ai_model
            )
            if not ready:
                ai_status["state"] = "offline"
                ai_status["model"] = ""
                ai_status["engine"] = ""
                ai_status["current_repo"] = ""
                await _wait_or_wake(wake_event, timeout=15)
                continue

            ai_status["model"] = model_id
            ai_status["engine"] = engine_info
            repo = await db.next_unanalyzed_repo(settings.ai_min_quality_score)
            if not repo:
                ai_status["state"] = "idle"
                ai_status["current_repo"] = ""
                await _wait_or_wake(wake_event, timeout=10)
                continue

            ai_status["state"] = "analyzing"
            ai_status["current_repo"] = repo["full_name"]
            res = await analyze_repository(
                repo, settings.ai_base_url, model_id, settings.ai_api_key
            )
            combined = await db.save_ai_analysis(
                repo["full_name"],
                ai_score=res.ai_score,
                category=res.category,
                is_spam=res.is_spam,
                summary_ru=res.summary_ru,
                ai_weight=settings.ai_weight,
            )
            ai_status["analyzed_session"] = int(ai_status.get("analyzed_session", 0)) + 1
            ai_status["last_repo"] = repo["full_name"]
            ai_status["last_ai_score"] = res.ai_score
            ai_status["last_combined"] = combined
            ai_status["last_error"] = ""
            await _wait_or_wake(wake_event, timeout=max(0.5, settings.ai_pause_seconds))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("AI analyzer error: %s", exc)
            ai_status["state"] = "error"
            ai_status["last_error"] = str(exc)
            await _wait_or_wake(wake_event, timeout=10)


@asynccontextmanager
async def lifespan(app: Starlette):
    db = CatalogDB(settings.database_path)
    await db.init_db()
    app.state.db = db
    sync_wake = asyncio.Event()
    ai_wake = asyncio.Event()
    app.state.sync_wake = sync_wake
    app.state.ai_wake = ai_wake
    app.state.sync_status = {
        "enabled": settings.auto_sync_enabled,
        "paused": False,
        "interval_seconds": settings.auto_sync_interval_seconds,
        "max_hourly_usage_pct": settings.api_max_hourly_usage_pct,
        "state": "idle" if settings.auto_sync_enabled else "disabled",
        "step_kind": "waiting" if settings.auto_sync_enabled else "disabled",
        "current_step": "starting" if settings.auto_sync_enabled else "disabled",
        "batch_current": 0,
        "batch_total": settings.auto_sync_batches,
        "batch_size": settings.graphql_batch_size,
        "batch_avg_seconds": 8.0,
        "current_archive": "",
        "archive_queued": 0,
        "archive_checked": 0,
        "next_archive": "",
        "pending_slots": 0,
        "last_run_at": "",
        "next_run_at": "",
        "last_queued": 0,
        "last_saved": 0,
        "last_error": "",
        "rate_limit": dict(LAST_RATE_LIMIT),
    }
    app.state.ai_status = {
        "enabled": settings.ai_enabled,
        "paused": False,
        "base_url": settings.ai_base_url,
        "state": "offline" if settings.ai_enabled else "disabled",
        "model": "",
        "engine": "",
        "current_repo": "",
        "last_repo": "",
        "last_ai_score": None,
        "last_combined": None,
        "analyzed_session": 0,
        "last_error": "",
    }
    sync_task: asyncio.Task[None] | None = None
    ai_task: asyncio.Task[None] | None = None
    if settings.auto_sync_enabled:
        sync_task = asyncio.create_task(
            _auto_sync_loop(db, app.state.sync_status, sync_wake)
        )
    if settings.ai_enabled:
        ai_task = asyncio.create_task(
            _ai_analyzer_loop(db, app.state.ai_status, ai_wake)
        )
    try:
        yield
    finally:
        for t in (sync_task, ai_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass


def _base_context(request: Request, lang_param: str | None = None) -> dict[str, Any]:
    lang = resolve_lang(
        lang_param, request.cookies.get("gems_lang"), settings.default_lang
    )
    return {
        "request": request,
        "lang": lang,
        "supported_langs": SUPPORTED_LANGS,
        "t": get_translations(lang),
        "app_name": __app_name__,
        "app_version": __version__,
        "base_url": settings.base_url.rstrip("/"),
    }


def _render_with_lang_cookie(
    template_name: str, context: dict[str, Any], lang_param: str | None
) -> HTMLResponse:
    response = templates.TemplateResponse(context["request"], template_name, context)
    if lang_param and lang_param.lower() in SUPPORTED_LANGS:
        response.set_cookie("gems_lang", lang_param.lower(), max_age=31536000)
    return response


def _int_param(raw: str | None, default: int, minimum: int = 0, maximum: int | None = None) -> int:
    try:
        val = int(raw) if raw is not None and raw != "" else default
    except ValueError:
        val = default
    if val < minimum:
        val = minimum
    if maximum is not None and val > maximum:
        val = maximum
    return val


def _float_param(raw: str | None, default: float = 0.0) -> float:
    try:
        return float(raw) if raw is not None and raw != "" else default
    except ValueError:
        return default


async def catalog_home(request: Request) -> HTMLResponse:
    qp = request.query_params
    q = qp.get("q", "")
    preset = qp.get("preset", "all")
    language = qp.get("language", "")
    topic = qp.get("topic", "")
    category = qp.get("category", "")
    min_score = _float_param(qp.get("min_score"), 0.0)
    page = _int_param(qp.get("page"), 1, minimum=1)
    lang = qp.get("lang")

    db = get_db(request)
    limit = 24
    offset = (page - 1) * limit

    repo_type = "all"
    max_stars: int | None = None
    has_releases = False
    upstream_abandoned = False
    ai_only = False

    if preset == "gems":
        max_stars = settings.max_stars_gem
    elif preset == "forks":
        repo_type = "fork"
    elif preset == "abandoned":
        repo_type = "fork"
        upstream_abandoned = True
    elif preset == "releases":
        has_releases = True
    elif preset == "ai_done":
        ai_only = True

    repos, total = await db.search_repositories(
        q=q,
        repo_type=repo_type,
        max_stars=max_stars,
        min_score=min_score,
        language=language,
        topic=topic,
        category=category,
        ai_only=ai_only,
        has_releases=has_releases,
        upstream_abandoned=upstream_abandoned,
        limit=limit,
        offset=offset,
    )
    stats = await db.get_stats()
    top_topics = await db.list_topics(limit=15)

    ctx = _base_context(request, lang)
    ctx.update(
        {
            "repos": repos,
            "total": total,
            "page": page,
            "total_pages": max(1, (total + limit - 1) // limit),
            "q": q,
            "preset": preset,
            "language": language,
            "topic": topic,
            "category": category,
            "ai_categories": AI_CATEGORIES,
            "min_score": min_score,
            "stats": stats,
            "top_topics": top_topics,
            "sync_status": getattr(request.app.state, "sync_status", {}),
            "ai_status": getattr(request.app.state, "ai_status", {}),
        }
    )
    return _render_with_lang_cookie("index.html", ctx, lang)


async def repo_detail(request: Request) -> HTMLResponse:
    owner = request.path_params["owner"]
    name = request.path_params["name"]
    lang = request.query_params.get("lang")

    db = get_db(request)
    repo = await db.get_repository(owner, name)
    ctx = _base_context(request, lang)
    if not repo:
        return templates.TemplateResponse(
            request,
            "info.html",
            {**ctx, "page_title": "404", "body_html": "<p>Repository not found.</p>"},
            status_code=404,
        )
    ctx["repo"] = repo
    return _render_with_lang_cookie("repo_detail.html", ctx, lang)


async def topic_page(request: Request) -> HTMLResponse:
    topic = request.path_params["topic"]
    page = _int_param(request.query_params.get("page"), 1, minimum=1)
    lang = request.query_params.get("lang")

    db = get_db(request)
    limit = 24
    repos, total = await db.search_repositories(
        topic=topic, limit=limit, offset=(page - 1) * limit
    )
    ctx = _base_context(request, lang)
    ctx.update(
        {
            "repos": repos,
            "total": total,
            "page": page,
            "total_pages": max(1, (total + limit - 1) // limit),
            "q": "",
            "preset": "all",
            "language": "",
            "topic": topic,
            "category": "",
            "ai_categories": AI_CATEGORIES,
            "min_score": 0.0,
            "stats": await db.get_stats(),
            "top_topics": await db.list_topics(limit=15),
            "sync_status": getattr(request.app.state, "sync_status", {}),
            "ai_status": getattr(request.app.state, "ai_status", {}),
        }
    )
    return _render_with_lang_cookie("index.html", ctx, lang)


async def submit_get(request: Request) -> HTMLResponse:
    lang = request.query_params.get("lang")
    ctx = _base_context(request, lang)
    return _render_with_lang_cookie("submit.html", ctx, lang)


async def submit_post(request: Request) -> HTMLResponse:
    form = await request.form()
    repo_url = str(form.get("repo_url", ""))
    lang_raw = form.get("lang")
    lang = str(lang_raw) if lang_raw else None

    ctx = _base_context(request, lang)
    t = ctx["t"]
    slug = parse_github_repo_slug(repo_url)
    if not slug:
        ctx["error"] = t["submit_invalid"]
        return _render_with_lang_cookie("submit.html", ctx, lang)

    full_slug = f"{slug[0]}/{slug[1]}"
    records = await enrich_batch([full_slug], token=settings.github_token)
    if not records:
        ctx["error"] = t["submit_not_found"]
        return _render_with_lang_cookie("submit.html", ctx, lang)

    rec = records[0]
    if rec.quality_score < settings.min_quality_score:
        ctx["error"] = t["submit_rejected"].format(
            score=rec.quality_score, min_score=settings.min_quality_score
        )
        return _render_with_lang_cookie("submit.html", ctx, lang)

    db = get_db(request)
    await db.upsert_repository(rec)
    ctx["success"] = t["submit_success"].format(
        name=rec.full_name, score=rec.quality_score
    )
    ctx["submitted_repo"] = rec.full_name
    return _render_with_lang_cookie("submit.html", ctx, lang)


async def about_page(request: Request) -> HTMLResponse:
    lang = request.query_params.get("lang")
    db = get_db(request)
    stats = await db.get_stats()
    sync = getattr(request.app.state, "sync_status", {})
    ai = getattr(request.app.state, "ai_status", {})
    ctx = _base_context(request, lang)
    t = ctx["t"]
    body = f"""
    <ul>
      <li><strong>Application:</strong> {__app_name__} v{__version__}</li>
      <li><strong>Storage:</strong> SQLite + FTS5 (<code>{settings.database_path}</code>)</li>
      <li><strong>Data Sources:</strong> GH Archive (<code>data.gharchive.org</code>) &amp; GitHub GraphQL/REST API</li>
      <li><strong>Indexed Repositories:</strong> {stats['total']} (≤50★ Gems: {stats['hidden_gems']}, Living Forks: {stats['living_forks']}, AI Analyzed: {stats.get('ai_analyzed', 0)})</li>
      <li><strong>Queue Size:</strong> {stats['queue_size']}</li>
      <li><strong>Auto-Sync:</strong> {sync.get('state', 'unknown')} (interval: {sync.get('interval_seconds', 0)}s, last saved: {sync.get('last_saved', 0)})</li>
      <li><strong>Gemma 4 / EdgeBridge AI:</strong> {ai.get('state', 'unknown')} ({ai.get('model') or 'no model loaded'}, {ai.get('base_url', '')})</li>
      <li><strong>Quality Threshold:</strong> {settings.min_quality_score}/100 (AI weight: {int(settings.ai_weight * 100)}%)</li>
    </ul>
    """
    ctx.update({"page_title": t["about_title"], "body_html": body})
    return _render_with_lang_cookie("info.html", ctx, lang)


async def help_page(request: Request) -> HTMLResponse:
    lang = request.query_params.get("lang")
    ctx = _base_context(request, lang)
    t = ctx["t"]
    body = """
    <h3>Scoring Formula (0–100)</h3>
    <ul>
      <li><strong>README &ge; 500 chars:</strong> +20 pts (detailed &ge; 2000 chars + headings: +10 pts)</li>
      <li><strong>About description &ge; 10 chars:</strong> +10 pts</li>
      <li><strong>Topics &ge; 2 tags:</strong> +10 pts</li>
      <li><strong>Valid LICENSE:</strong> +15 pts</li>
      <li><strong>GitHub Releases:</strong> +15 pts</li>
      <li><strong>CI Workflows (<code>.github/workflows</code>):</strong> +10 pts</li>
      <li><strong>Living Fork (&ge; 3 commits ahead):</strong> +10 pts</li>
      <li><strong>Abandoned Upstream (&gt; 30 days newer than parent):</strong> +10 pts</li>
    </ul>
    <p>Archived repositories, READMEs under 150 chars, and unmodified mirror forks are automatically excluded.</p>
    """
    ctx.update({"page_title": t["help_title"], "body_html": body})
    return _render_with_lang_cookie("info.html", ctx, lang)


async def readme_page(request: Request) -> HTMLResponse:
    lang = request.query_params.get("lang")
    ctx = _base_context(request, lang)
    t = ctx["t"]
    content = (
        README_PATH.read_text(encoding="utf-8")
        if README_PATH.exists()
        else "README.md not found."
    )
    escaped = (
        content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    ctx.update(
        {"page_title": t["readme_title"], "body_html": f"<pre>{escaped}</pre>"}
    )
    return _render_with_lang_cookie("info.html", ctx, lang)


async def api_repos(request: Request) -> JSONResponse:
    qp = request.query_params
    max_stars_raw = qp.get("max_stars")
    max_stars = _int_param(max_stars_raw, 0) if max_stars_raw else None

    db = get_db(request)
    repos, total = await db.search_repositories(
        q=qp.get("q", ""),
        repo_type=qp.get("repo_type", "all"),
        max_stars=max_stars,
        min_score=_float_param(qp.get("min_score"), 0.0),
        language=qp.get("language", ""),
        topic=qp.get("topic", ""),
        category=qp.get("category", ""),
        ai_only=qp.get("ai_only", "").lower() in {"1", "true", "yes"},
        has_releases=qp.get("has_releases", "").lower() in {"1", "true", "yes"},
        upstream_abandoned=qp.get("upstream_abandoned", "").lower() in {"1", "true", "yes"},
        limit=_int_param(qp.get("limit"), 24, minimum=1, maximum=100),
        offset=_int_param(qp.get("offset"), 0, minimum=0),
    )
    return JSONResponse({"total": total, "items": repos})


async def sitemap(request: Request) -> Response:
    db = get_db(request)
    slugs = await db.list_all_slugs()
    topics = await db.list_topics(limit=100)
    base = settings.base_url.rstrip("/")

    urls = [f"<url><loc>{base}/</loc></url>"]
    for topic, _ in topics:
        urls.append(f"<url><loc>{base}/topics/{topic}</loc></url>")
    for full_name, lastmod in slugs:
        urls.append(
            f"<url><loc>{base}/r/{full_name}</loc><lastmod>{lastmod}</lastmod></url>"
        )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>"
    )
    return Response(content=xml, media_type="application/xml")


async def robots(request: Request) -> PlainTextResponse:
    base = settings.base_url.rstrip("/")
    return PlainTextResponse(f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")


async def api_sync_status(request: Request) -> JSONResponse:
    sync = getattr(request.app.state, "sync_status", {})
    ai = getattr(request.app.state, "ai_status", {})
    stats = await get_db(request).get_stats()
    return JSONResponse({"sync": sync, "ai": ai, "stats": stats})


async def api_control(request: Request) -> JSONResponse:
    """Pause, resume, or trigger immediate cycle for sync and/or Gemma 4 AI analyzer."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    target = str(body.get("target", "")).lower()
    action = str(body.get("action", "")).lower()
    if target not in {"sync", "ai", "all"} or action not in {"pause", "resume", "run_now"}:
        return JSONResponse({"error": "Invalid target or action"}, status_code=400)

    sync = getattr(request.app.state, "sync_status", {})
    ai = getattr(request.app.state, "ai_status", {})
    sync_wake: asyncio.Event | None = getattr(request.app.state, "sync_wake", None)
    ai_wake: asyncio.Event | None = getattr(request.app.state, "ai_wake", None)

    if target in {"sync", "all"}:
        if action == "pause":
            sync["paused"] = True
            if sync.get("state") != "running":
                sync["state"] = "paused"
                sync["step_kind"] = "paused"
                sync["current_step"] = "paused"
                sync["next_run_at"] = ""
        else:
            sync["paused"] = False
            if sync.get("state") == "paused":
                sync["state"] = "idle"
                sync["step_kind"] = "waiting"
            if sync_wake is not None:
                sync_wake.set()

    if target in {"ai", "all"}:
        if action == "pause":
            ai["paused"] = True
            if ai.get("state") != "analyzing":
                ai["state"] = "paused"
                ai["current_repo"] = ""
        else:
            ai["paused"] = False
            if ai.get("state") == "paused":
                ai["state"] = "idle"
            if ai_wake is not None:
                ai_wake.set()

    return JSONResponse({"ok": True, "sync": sync, "ai": ai})


async def backfill_page(request: Request) -> HTMLResponse:
    lang = request.query_params.get("lang")
    cal = await get_db(request).get_backfill_calendar()
    ctx = _base_context(request, lang)
    ctx["cal"] = cal
    return _render_with_lang_cookie("backfill.html", ctx, lang)


async def api_backfill_status(request: Request) -> JSONResponse:
    cal = await get_db(request).get_backfill_calendar()
    return JSONResponse(cal["summary"])


routes = [
    Route("/", catalog_home, methods=["GET"]),
    Route("/r/{owner}/{name}", repo_detail, methods=["GET"]),
    Route("/topics/{topic}", topic_page, methods=["GET"]),
    Route("/submit", submit_get, methods=["GET"]),
    Route("/submit", submit_post, methods=["POST"]),
    Route("/backfill", backfill_page, methods=["GET"]),
    Route("/about", about_page, methods=["GET"]),
    Route("/help", help_page, methods=["GET"]),
    Route("/readme", readme_page, methods=["GET"]),
    Route("/api/repos", api_repos, methods=["GET"]),
    Route("/api/sync-status", api_sync_status, methods=["GET"]),
    Route("/api/control", api_control, methods=["POST"]),
    Route("/api/backfill-status", api_backfill_status, methods=["GET"]),
    Route("/sitemap.xml", sitemap, methods=["GET"]),
    Route("/robots.txt", robots, methods=["GET"]),
]

app = Starlette(routes=routes, lifespan=lifespan)
