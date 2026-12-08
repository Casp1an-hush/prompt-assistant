# -*- coding: utf-8 -*-
"""HTTP 接口冒烟测试：不调用任何真实上游，只验证校验分支与元信息。"""
from __future__ import annotations

import pytest

import config

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

client = TestClient(app)


def test_health():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == config.VERSION
    assert body["rules_loaded"] > 0
    assert body["active_requests"] == 0


def test_index_page():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Prompt Assistant" in resp.text


def test_options_exposes_four_models():
    body = client.get("/api/options").json()
    assert len(body["models"]) == 4
    assert all("video" in m for m in body["models"])
    assert "history" in body["features"]


def test_rewrite_rejects_empty_prompt():
    resp = client.post("/api/rewrite", json={"prompt": "   ", "model": "gpt-image"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "empty"


def test_rewrite_rejects_unknown_model():
    resp = client.post("/api/rewrite", json={"prompt": "一只猫", "model": "not-a-model"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "unknown_model"


def test_stream_rejects_empty_prompt():
    resp = client.post("/api/stream", json={"prompt": "", "model": "gpt-image"})
    assert resp.status_code == 400


def test_reload_forbidden_in_prod():
    resp = client.post("/api/admin/reload")
    assert resp.status_code == 403


def test_history_endpoints_on_empty_db():
    assert client.get("/api/history").json() == {"items": []}
    assert client.delete("/api/history").json() == {"deleted": 0}
    assert client.get("/api/history/no-such-id").status_code == 404


def test_breakdown_json_endpoint(monkeypatch):
    """导出接口把编辑后的卡片原样交给前端，不调用模型。"""
    import json

    import breakdown as bd

    result = bd.attach_prompts(bd.parse(json.dumps({
        "characters": [{"name": "林晚", "label": "主状态"}],
        "scenes": [], "props": [],
    }, ensure_ascii=False)), "2D")
    result["characters"][0]["prompt"] = "改过的提示词"
    resp = client.post("/api/breakdown/json", json={
        "characters": result["characters"], "scenes": [], "props": [], "style": "2D",
    })
    assert resp.status_code == 200
    data = json.loads(resp.json()["json"])
    assert data["style"] == "2D"
    assert data["characters"][0]["prompt"] == "改过的提示词"


def test_breakdown_cache_hits_without_model(monkeypatch):
    """同样文本+画风第二次拆解走缓存，不再调用模型，历史里留下 cached 标记。"""
    import json

    import breakdown as bd
    import llm

    script = "第一集\n1-1\n" + "雨夜，林晚冲上天台，栏杆边站着一个人。" * 3
    calls = []

    def fake_sync(text, style):
        calls.append(1)
        return (bd.parse(json.dumps({
            "characters": [{"name": "林晚", "label": "主状态"}],
            "scenes": [], "props": [],
        }, ensure_ascii=False)), {})

    monkeypatch.setattr(llm, "breakdown_sync", fake_sync)

    payload = {"text": script, "style": "2D"}
    first = client.post("/api/breakdown", json=payload)
    assert first.status_code == 200
    assert first.json()["cached"] is False
    assert len(calls) == 1

    second = client.post("/api/breakdown", json=payload)
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert len(calls) == 1  # 第二次没有再调模型
    assert second.json()["characters"] == first.json()["characters"]

    items = client.get("/api/history?kind=breakdown").json()["items"]
    assert len(items) == 2
    assert any(item["cached"] for item in items)


def test_breakdown_history_restores_result(monkeypatch):
    """拆解历史详情带 result 字段，前端可以直接恢复卡片。"""
    import json

    import llm

    script = "第一集\n1-1\n" + "雨夜，林晚冲上天台，栏杆边站着一个人。" * 3
    monkeypatch.setattr(llm, "breakdown_sync", lambda text, style: (
        {"characters": [{"name": "林晚", "label": "主状态"}], "scenes": [], "props": []}, {}))

    created = client.post("/api/breakdown", json={"text": script, "style": "国漫"}).json()
    items = client.get("/api/history?kind=breakdown").json()["items"]
    assert items
    detail = client.get("/api/history/" + items[0]["id"]).json()
    assert detail["result"]["characters"][0]["name"] == "林晚"
    assert created["style"] == "国漫"
