# -*- coding: utf-8 -*-
"""v0.3.0 提示词库 REST 接口测试。TDD：先红后绿。"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app import app

client = TestClient(app)


def _add(text="测试提示词", **kw):
    body = {"text": text, **kw}
    resp = client.post("/api/v1/prompts", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_prompt_returns_201_with_location():
    resp = client.post("/api/v1/prompts", json={"text": "一条提示词"})
    assert resp.status_code == 201
    assert resp.headers.get("location", "").endswith(resp.json()["id"])
    assert resp.json()["enabled"] is True


def test_create_rejects_empty_text():
    resp = client.post("/api/v1/prompts", json={"text": "   "})
    assert resp.status_code in (400, 422)


def test_list_prompts():
    _add("第一条")
    _add("第二条")
    resp = client.get("/api/v1/prompts")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2


def test_list_paginated():
    for i in range(5):
        _add("第{}条".format(i))
    resp = client.get("/api/v1/prompts?page=2&per_page=2")
    data = resp.json()
    assert data["total"] == 5
    assert data["page"] == 2
    assert len(data["items"]) == 2


def test_list_filter_by_tag():
    _add("甲", tags=["场景"])
    _add("乙", tags=["人物"])
    resp = client.get("/api/v1/prompts?tag=场景")
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["text"] == "甲"


def test_get_prompt():
    item = _add("单条查询")
    resp = client.get("/api/v1/prompts/" + item["id"])
    assert resp.status_code == 200
    assert resp.json()["text"] == "单条查询"


def test_get_missing_returns_404():
    resp = client.get("/api/v1/prompts/nope")
    assert resp.status_code == 404


def test_patch_prompt():
    item = _add("改之前")
    resp = client.patch("/api/v1/prompts/" + item["id"], json={"score": 9, "enabled": False})
    assert resp.status_code == 200
    data = resp.json()
    assert data["score"] == 9
    assert data["enabled"] is False


def test_delete_prompt_returns_204():
    item = _add("删除我")
    resp = client.delete("/api/v1/prompts/" + item["id"])
    assert resp.status_code == 204
    assert client.get("/api/v1/prompts/" + item["id"]).status_code == 404


def test_effective_returns_selected_only():
    _add("低分", score=1)
    item = _add("高分", score=10)
    resp = client.get("/api/v1/prompts/effective")
    assert resp.status_code == 200
    data = resp.json()
    assert data["injection"] is not None
    assert "高分" in data["injection"]
    assert any(x["id"] == item["id"] for x in data["items"])


def test_effective_empty_library():
    resp = client.get("/api/v1/prompts/effective")
    data = resp.json()
    assert data["items"] == []
    assert data["injection"] is None


def test_export_endpoint():
    _add("导出一条", tags=["t"], score=6)
    resp = client.get("/api/v1/prompts/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    data = resp.json()
    assert isinstance(data, list) and data[0]["text"] == "导出一条"


def test_import_endpoint():
    payload = {"items": [
        {"text": "批量一", "score": 5},
        {"text": "批量二", "tags": ["b"], "score": 7},
    ]}
    resp = client.post("/api/v1/prompts/import", json=payload)
    assert resp.status_code == 201
    assert resp.json()["imported"] == 2
    assert client.get("/api/v1/prompts").json()["total"] == 2
