"""Unit and integration tests for Gemma 4 / EdgeBridge AI analyzer."""

import json
from pathlib import Path

import httpx
import pytest

from catalog.ai.gemma_analyzer import analyze_repository, probe_edgebridge
from catalog.db.repo import CatalogDB, RepositoryRecord


@pytest.mark.asyncio
async def test_probe_edgebridge_health_and_offline():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "loadedModelId": "gemma-4-e2b-it-gpu",
                    "activeEngine": "litert_lm",
                    "activeAccelerator": "GPU",
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ready, model_id, engine = await probe_edgebridge(
            "http://127.0.0.1:8080/v1", client=client
        )
        assert ready is True
        assert model_id == "gemma-4-e2b-it-gpu"
        assert engine == "litert_lm/GPU"

    def down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with httpx.AsyncClient(transport=httpx.MockTransport(down_handler)) as client:
        ready, model_id, _ = await probe_edgebridge(
            "http://127.0.0.1:8080/v1", client=client
        )
        assert ready is False
        assert model_id == ""


@pytest.mark.asyncio
async def test_analyze_repository_and_hybrid_score(tmp_path: Path):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "ai_score": 8.6,
                                    "category": "devtools",
                                    "is_spam": False,
                                    "summary_ru": "Лёгкий CLI-инструмент для анализа логов.",
                                }
                            )
                        }
                    }
                ]
            },
        )

    db = CatalogDB(tmp_path / "ai.db")
    await db.init_db()
    await db.upsert_repository(
        RepositoryRecord(
            full_name="alice/log-scout",
            owner="alice",
            name="log-scout",
            description="CLI log inspector",
            quality_score=80.0,
            readme_text="# Log Scout\nInspects logs quickly.",
        )
    )
    await db.upsert_repository(
        RepositoryRecord(
            full_name="spam/empty-wrapper",
            owner="spam",
            name="empty-wrapper",
            description="SEO template",
            quality_score=70.0,
            readme_text="# SEO Template\nBuy now.",
        )
    )

    repo = await db.next_unanalyzed_repo(0.0)
    assert repo is not None
    assert repo["full_name"] == "alice/log-scout"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await analyze_repository(
            repo, "http://127.0.0.1:8080/v1", "gemma-4-e2b-it-gpu", client=client
        )

    assert captured["body"]["enable_thinking"] is False
    assert captured["body"]["response_format"]["type"] == "json_object"
    assert res.ai_score == 8.6
    assert res.category == "devtools"

    combined = await db.save_ai_analysis(
        repo["full_name"],
        ai_score=res.ai_score,
        category=res.category,
        is_spam=res.is_spam,
        summary_ru=res.summary_ru,
        ai_weight=0.50,
    )
    # 50% of 80.0 + 50% of (8.6 * 10 = 86.0) = 83.0
    assert combined == 83.0

    # Spam repo gets demoted to 0.0
    spam_combined = await db.save_ai_analysis(
        "spam/empty-wrapper",
        ai_score=1.0,
        category="other",
        is_spam=True,
        summary_ru="Пустой шаблон.",
        ai_weight=0.50,
    )
    assert spam_combined == 0.0

    items, total = await db.search_repositories(category="devtools")
    assert total == 1
    assert items[0]["full_name"] == "alice/log-scout"


def test_extract_json_handles_double_wrapped_edgebridge_output():
    from catalog.ai.gemma_analyzer import _extract_json_obj

    weird = '{"{"ai_score": 7.5, "category": "devtools", "is_spam": false, "summary_ru": "Тест"}}'
    parsed = _extract_json_obj(weird)
    assert parsed["ai_score"] == 7.5
    assert parsed["category"] == "devtools"

    truncated = '{"{"ai_score": 8.0, "category": "android", "is_spam": false, "summary_ru": "Обрезанный текст'
    parsed_t = _extract_json_obj(truncated)
    assert parsed_t["ai_score"] == 8.0
    assert parsed_t["category"] == "android"
    assert parsed_t["summary_ru"] == "Обрезанный текст"
