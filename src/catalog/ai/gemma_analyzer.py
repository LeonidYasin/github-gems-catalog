"""Semantic repository analyzer powered by Gemma 4 via EdgeBridge AI."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

AI_CATEGORIES = (
    "ai-agents",
    "devtools",
    "android",
    "self-hosted",
    "security",
    "web",
    "data",
    "media",
    "library",
    "other",
)

RESPONSE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ai_score": {"type": "number"},
        "category": {"type": "string", "enum": list(AI_CATEGORIES)},
        "is_spam": {"type": "boolean"},
        "summary_ru": {"type": "string"},
    },
    "required": ["ai_score", "category", "is_spam", "summary_ru"],
    "additionalProperties": False,
}


@dataclass
class AiAnalysisResult:
    ai_score: float
    category: str
    is_spam: bool
    summary_ru: str
    model_id: str = ""


def _root_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if clean.endswith("/v1"):
        return clean[:-3]
    return clean


def _v1_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if clean.endswith("/v1"):
        return clean
    return f"{clean}/v1"


def _auth_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


async def probe_edgebridge(
    base_url: str,
    api_key: str = "",
    preferred_model: str = "",
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str, str]:
    """Check if EdgeBridge AI (or compatible OpenAI server) is ready with a loaded model."""
    root = _root_url(base_url)
    v1 = _v1_url(base_url)
    headers = _auth_headers(api_key)
    owns = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=3.0)
    try:
        model_id = preferred_model.strip()
        engine_info = ""
        try:
            hr = await client.get(f"{root}/health", headers=headers)
            if hr.status_code == 200:
                hdata = hr.json()
                loaded = hdata.get("loadedModelId") or ""
                if loaded and not model_id:
                    model_id = loaded
                accel = hdata.get("activeAccelerator") or ""
                eng = hdata.get("activeEngine") or ""
                engine_info = f"{eng}/{accel}".strip("/")
                if hdata.get("status") == "ok" and model_id:
                    return True, model_id, engine_info
        except (httpx.HTTPError, ValueError):
            pass

        mr = await client.get(f"{v1}/models", headers=headers)
        if mr.status_code != 200:
            return False, "", ""
        models = (mr.json().get("data") or [])
        if not models:
            return False, "", ""
        if not model_id:
            for m in models:
                eb = m.get("edgebridge") or {}
                if eb.get("loaded") and not eb.get("isEmbedding"):
                    model_id = m.get("id", "")
                    break
            if not model_id:
                model_id = models[0].get("id", "")
        return bool(model_id), model_id, engine_info
    except (httpx.HTTPError, ValueError):
        return False, "", ""
    finally:
        if owns:
            await client.aclose()


def _normalize_category(raw: str) -> str:
    low = raw.strip().lower()
    if low in AI_CATEGORIES:
        return low
    if any(k in low for k in ("ai", "llm", "agent", "ml", "gpt", "rag")):
        return "ai-agents"
    if any(k in low for k in ("android", "kotlin", "flutter", "xposed", "mobile", "ios")):
        return "android"
    if any(k in low for k in ("self-host", "docker", "home assistant", "homelab", "server", "daemon")):
        return "self-hosted"
    if any(k in low for k in ("sec", "bypass", "pentest", "auth", "crypto", "vuln")):
        return "security"
    if any(k in low for k in ("cli", "dev", "sdk", "git", "test", "lint", "debug", "build", "tool")):
        return "devtools"
    if any(k in low for k in ("web", "http", "css", "html", "react", "frontend", "api")):
        return "web"
    if any(k in low for k in ("data", "sql", "db", "parse", "etl", "analytics")):
        return "data"
    if any(k in low for k in ("media", "audio", "video", "iptv", "music", "image", "ffmpeg")):
        return "media"
    if any(k in low for k in ("lib", "framework", "package", "module")):
        return "library"
    return "other"


def _build_prompt(repo: dict[str, Any]) -> str:
    readme = (repo.get("readme_text") or repo.get("readme_excerpt") or "")[:1200]
    topics = ", ".join(repo.get("topics") or [])
    cats = ", ".join(AI_CATEGORIES)
    fork_note = ""
    if repo.get("is_fork"):
        fork_note = (
            f"Fork of {repo.get('parent_full_name') or 'unknown'}, "
            f"commits_ahead={repo.get('commits_ahead', 0)}, "
            f"upstream_abandoned={bool(repo.get('upstream_abandoned'))}."
        )
    return (
        "Оцени GitHub-репозиторий. Верни ТОЛЬКО JSON объект с полями:\n"
        '- "ai_score": число от 0 до 10 (0-2=пустышка/спам, 3-5=нишевый/обычный, 6-8=полезный рабочий инструмент, 9-10=выдающийся проект)\n'
        f'- "category": ровно одно из [{cats}]\n'
        '- "is_spam": true/false\n'
        '- "summary_ru": 1-2 коротких предложения на русском о сути и пользе проекта.\n\n'
        f"Repo: {repo.get('full_name')}\n"
        f"Language: {repo.get('language') or 'Unknown'} | Stars: {repo.get('stars', 0)} | "
        f"Commits: {repo.get('total_commits', 0)} | Tests: {bool(repo.get('has_tests'))} | "
        f"Releases: {bool(repo.get('has_releases'))}\n"
        f"Description: {repo.get('description') or ''}\n"
        f"Topics: {topics}\n"
        f"{fork_note}\n"
        f"README:\n{readme}"
    )


def _extract_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(cleaned, idx)
            if isinstance(obj, dict) and (
                "ai_score" in obj or "summary_ru" in obj or "category" in obj
            ):
                return obj
        except json.JSONDecodeError:
            continue
    # Fallback 1: unquoted keys
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    candidate = m.group(0) if m else cleaned
    fixed = re.sub(r'([,{]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:', r'\1"\2":', candidate)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        pass

    # Fallback 2: field-by-field regex extraction (handles truncated summary_ru)
    score_m = re.search(r'"?ai_score"?\s*:\s*([0-9]+(?:\.[0-9]+)?)', cleaned)
    if not score_m:
        raise ValueError(f"Could not parse JSON from model output: {cleaned[:120]}")
    cat_m = re.search(r'"?category"?\s*:\s*"([^"]+)"', cleaned)
    spam_m = re.search(r'"?is_spam"?\s*:\s*(true|false)', cleaned, re.IGNORECASE)
    sum_m = re.search(r'"?summary_ru"?\s*:\s*"(.*)', cleaned, flags=re.DOTALL)
    summary = ""
    if sum_m:
        summary = sum_m.group(1).strip().rstrip('}" \n\r\t')
    return {
        "ai_score": float(score_m.group(1)),
        "category": cat_m.group(1) if cat_m else "other",
        "is_spam": (spam_m.group(1).lower() == "true") if spam_m else False,
        "summary_ru": summary,
    }


async def analyze_repository(
    repo: dict[str, Any],
    base_url: str,
    model_id: str,
    api_key: str = "",
    client: httpx.AsyncClient | None = None,
) -> AiAnalysisResult:
    """Analyze one repository with Gemma 4 via OpenAI-compatible chat completions."""
    v1 = _v1_url(base_url)
    headers = _auth_headers(api_key)
    payload = {
        "model": model_id,
        "messages": [
            {
                "role": "system",
                "content": "You are a strict technical software scout. Output valid JSON only.",
            },
            {"role": "user", "content": _build_prompt(repo)},
        ],
        "stream": False,
        "temperature": 0.1,
        "max_tokens": 350,
        "enable_thinking": False,
        "response_format": {"type": "json_object"},
    }

    owns = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=90.0)
    try:
        resp = await client.post(f"{v1}/chat/completions", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        content = (
            ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        )
        parsed = _extract_json_obj(content)

        raw_score = float(parsed.get("ai_score") or 0.0)
        ai_score = round(max(0.0, min(10.0, raw_score)), 1)
        category = _normalize_category(str(parsed.get("category") or "other"))
        is_spam = bool(parsed.get("is_spam", False))
        summary_ru = str(parsed.get("summary_ru") or "").strip()[:500]
        return AiAnalysisResult(
            ai_score=ai_score,
            category=category,
            is_spam=is_spam,
            summary_ru=summary_ru,
            model_id=model_id,
        )
    finally:
        if owns:
            await client.aclose()
