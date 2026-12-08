# -*- coding: utf-8 -*-
"""全部 HTTP 接口。按职责分组，以后加模块直接新增 router 即可。"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

import config
import breakdown
import errors
import llm
import promptlib
import rules
import store

log = logging.getLogger("studio.api")
router = APIRouter(prefix="/api")


class RewriteRequest(BaseModel):
    prompt: str
    model: str
    scene_type: str = ""
    style: str = ""
    ratio: str = ""
    duration: str = "自动"


def _validate(req: RewriteRequest):
    if not req.prompt.strip():
        return None, JSONResponse({"error": "请先写点什么，再交给它改写。", "code": "empty"}, status_code=400)
    if req.model not in rules.MODELS:
        return None, JSONResponse(
            {"error": "未知模型：{}".format(req.model), "code": "unknown_model"}, status_code=400
        )
    return req.model_dump(), None


def _sse(event: str, data: dict) -> str:
    return "event: {}\ndata: {}\n\n".format(event, json.dumps(data, ensure_ascii=False))


def _record(rid: str, params: dict, result: dict | None, started: float, status: str,
            error: str = "", cached: bool = False, usage: dict | None = None) -> dict:
    usage = usage or {}
    payload = {
        "id": rid,
        "created_at": started,
        "model": params.get("model"),
        "scene_type": params.get("scene_type", ""),
        "style": params.get("style", ""),
        "ratio": params.get("ratio", ""),
        "duration": params.get("duration", "自动"),
        "input": params.get("prompt", ""),
        "scene": (result or {}).get("scene", ""),
        "reason": (result or {}).get("reason", ""),
        "result_prompt": (result or {}).get("prompt", ""),
        "changes_json": json.dumps((result or {}).get("changes", []), ensure_ascii=False),
        "latency_ms": int((time.time() - started) * 1000),
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "status": status,
        "error": error,
        "cached": int(cached),
    }
    try:
        store.log_request(payload)
    except Exception:
        log.exception("写请求日志失败（不影响本次改写）")
    return payload


# ---------------------------------------------------------------- 元信息

@router.get("/options")
def options():
    return {
        **rules.options(),
        "features": {
            "history": True,
            "templates": False,
            "favorites": True,   # v0.3.0 个人提示词库已上线
            "compare": False,
        },
        "backgrounds": sorted(p.name for p in (config.STATIC_DIR / "backgrounds").glob("*.jpeg"))
        if (config.STATIC_DIR / "backgrounds").exists() else [],
    }


@router.get("/health")
def health():
    return {
        "status": "ok",
        "version": config.VERSION,
        "dev_mode": config.DEV_MODE,
        "rules_loaded": len(rules.MODELS),
        "key_configured": bool(config.api_key()),
        "demo_mode": config.demo_mode(),          # 无 key 时为离线演示模式 / offline demo when no key
        "active_requests": llm.active_slots(),   # 当前占用的并发名额
    }


@router.post("/admin/reload")
def reload_rules():
    if not config.DEV_MODE:
        return JSONResponse({"error": "仅开发模式可热重载规则"}, status_code=403)
    data = rules.reload_rules()
    return {"reloaded": True, "models": len(data["models"]), "scene_types": len(data["scene_types"])}


# ---------------------------------------------------------------- 改写

@router.post("/stream")
def stream(req: RewriteRequest):
    """SSE 流式改写：meta → delta×N → done / error。"""
    params, error = _validate(req)
    if error:
        return error
    key = store.cache_key(params)
    cached = store.cache_get(key)

    # 名额在进入流式响应之前申请。客户端断连时生成器 finally 未必执行，
    # 所以释放同时挂在响应 background 上，再由 llm 的槽位超时兜底。
    token = None
    if not cached:
        try:
            token = llm.acquire_slot()
        except errors.BusyError as exc:
            err = errors.from_exception(exc)
            return JSONResponse({"error": err.message, **err.as_dict()}, status_code=err.http_status)

    def generate():
        rid = store.new_id()
        started = time.time()
        yield _sse("start", {"request_id": rid, "cached": bool(cached)})

        if cached:
            log.info("rid=%s 命中缓存 model=%s", rid, params["model"])
            yield _sse("meta", {"scene": cached.get("scene", ""), "reason": cached.get("reason", "")})
            yield _sse("done", {
                **cached,
                "request_id": rid,
                "cached": True,
                "latency_ms": 0,
            })
            return

        try:
            final = None
            for event in llm.rewrite_stream_events(params, token):
                kind = event["type"]
                if kind == "delta":
                    yield _sse("delta", {"text": event["text"]})
                elif kind == "meta":
                    yield _sse("meta", {"scene": event["scene"], "reason": event["reason"]})
                elif kind == "done":
                    final = event["result"]
                    store.cache_put(key, final)
                    latency = int((time.time() - started) * 1000)
                    _record(rid, params, final, started, "ok", cached=False)
                    log.info(
                        "rid=%s model=%s scene=%s latency=%dms chars=%d",
                        rid, params["model"], final.get("scene", ""), latency, len(final.get("prompt", "")),
                    )
                    yield _sse("done", {**final, "request_id": rid, "cached": False, "latency_ms": latency})
            if final is None:
                raise errors.StudioError("empty_result", "这次没拿到改写结果，再试一次。", True, 502)
        except Exception as exc:  # noqa: BLE001
            err = errors.from_exception(exc)
            log.exception("rid=%s 改写失败 code=%s", rid, err.code)
            _record(rid, params, None, started, "error", error=err.message)
            yield _sse("error", err.as_dict())

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
        background=BackgroundTask(llm.release_slot, token) if token else None,
    )


@router.post("/rewrite")
def rewrite(req: RewriteRequest):
    """同步改写：保留给脚本调用与降级使用，返回结构化的四个字段。"""
    params, error = _validate(req)
    if error:
        return error
    rid = store.new_id()
    started = time.time()
    key = store.cache_key(params)
    cached = store.cache_get(key)
    if cached:
        return {**cached, "request_id": rid, "cached": True, "latency_ms": 0}

    try:
        result, usage = llm.rewrite_sync(params)
    except Exception as exc:  # noqa: BLE001
        err = errors.from_exception(exc)
        log.exception("rid=%s 同步改写失败 code=%s", rid, err.code)
        _record(rid, params, None, started, "error", error=err.message)
        return JSONResponse({"error": err.message, **err.as_dict()}, status_code=err.http_status)

    store.cache_put(key, result)
    _record(rid, params, result, started, "ok", usage=usage)
    latency = int((time.time() - started) * 1000)
    log.info("rid=%s model=%s scene=%s latency=%dms", rid, params["model"], result.get("scene", ""), latency)
    return {**result, "request_id": rid, "cached": False, "latency_ms": latency, "usage": usage}


# ---------------------------------------------------------------- 剧本拆解

class BreakdownRequest(BaseModel):
    text: str
    style: str = ""


@router.post("/breakdown")
def breakdown_script(req: BreakdownRequest):
    """按集-场分段的长文本 → 人物模卡 / 场景图 / 道具图。"""
    problems = breakdown.validate_script(req.text)
    if problems:
        return JSONResponse(
            {
                "error": breakdown.problem_message(problems[0]),
                "problems": problems,
                "code": problems[0]["code"],
            },
            status_code=400,
        )

    started = time.time()
    key = store.breakdown_cache_key(req.text, req.style)
    cached = store.cache_get(key)

    if cached:
        # 命中缓存：直接返回整份结果（含 markdown / segments），不再调用模型。
        # 同样写一条历史，让用户看得见这次访问，并标记 cached=1。
        store.log_request({
            "id": store.new_id(),
            "created_at": started,
            "kind": "breakdown",
            "model": req.style,
            "style": req.style,
            "input": req.text,
            "changes_json": json.dumps(cached.get("counts", {}), ensure_ascii=False),
            "result_json": json.dumps(cached, ensure_ascii=False),
            "latency_ms": 0,
            "status": "ok",
            "cached": 1,
        })
        log.info("breakdown cache hit style=%s chars=%d", req.style, len(req.text))
        return {**cached, "request_id": store.new_id(), "cached": True, "latency_ms": 0}

    try:
        result, usage = llm.breakdown_sync(req.text, req.style)
    except Exception as exc:  # noqa: BLE001
        err = errors.from_exception(exc)
        log.exception("剧本拆解失败 code=%s", err.code)
        return JSONResponse({"error": err.message, **err.as_dict()}, status_code=err.http_status)

    result = breakdown.attach_prompts(result, req.style)
    latency = int((time.time() - started) * 1000)

    counts = {
        "characters": len(result["characters"]),
        "scenes": len(result["scenes"]),
        "props": len(result["props"]),
    }
    payload = {
        **result,
        "style": req.style,
        "demo": config.demo_mode(),
        "markdown": breakdown.to_markdown(result, req.style),
        "segments": breakdown.segments(req.text),
        "counts": counts,
    }
    store.cache_put(key, payload)
    store.log_request({
        "id": store.new_id(),
        "created_at": started,
        "kind": "breakdown",
        "model": req.style,
        "style": req.style,
        "input": req.text,
        "changes_json": json.dumps(counts, ensure_ascii=False),
        "result_json": json.dumps(payload, ensure_ascii=False),
        "latency_ms": latency,
        "status": "ok",
        "cached": 0,
    })
    log.info(
        "breakdown chars=%d style=%s chars_cards=%d scenes=%d props=%d latency=%dms",
        len(req.text), req.style,
        counts["characters"], counts["scenes"], counts["props"], latency,
    )
    return {**payload, "request_id": store.new_id(), "cached": False, "latency_ms": latency,
            "usage": usage}


class MarkdownRequest(BaseModel):
    characters: list = []
    scenes: list = []
    props: list = []
    style: str = ""


@router.post("/breakdown/markdown")
def breakdown_markdown(req: MarkdownRequest):
    """把（可能已被用户修改过的）卡片重新拼成 Markdown。"""
    result = {
        "characters": req.characters,
        "scenes": req.scenes,
        "props": req.props,
    }
    return {"markdown": breakdown.to_markdown(result, req.style)}


@router.post("/breakdown/json")
def breakdown_json(req: MarkdownRequest):
    """把（可能已被用户修改过的）卡片导出为 JSON，供程序继续处理。"""
    result = {
        "characters": req.characters,
        "scenes": req.scenes,
        "props": req.props,
    }
    return {"json": breakdown.to_json(result, req.style)}


# ---------------------------------------------------------------- 历史

@router.get("/history")
def history(limit: int = 20, kind: str = ""):
    return {"items": store.history(limit, kind)}


@router.get("/history/{item_id}")
def history_detail(item_id: str):
    item = store.history_get(item_id)
    if not item:
        return JSONResponse({"error": "找不到这条记录"}, status_code=404)
    return item


@router.delete("/history/{item_id}")
def history_delete(item_id: str):
    if not store.history_delete(item_id):
        return JSONResponse({"error": "找不到这条记录"}, status_code=404)
    return {"deleted": True}


@router.delete("/history")
def history_clear(kind: str = ""):
    return {"deleted": store.history_clear(kind)}


# ---------------------------------------------------------------- v0.3.0 个人提示词库
# 新接口统一走 /api/v1/，不污染上面已发布的 /api/* 老契约。

v1 = APIRouter(prefix="/api/v1/prompts", tags=["prompts"])


class PromptCreate(BaseModel):
    text: str
    source_url: str = ""
    tags: list[str] = []
    score: int = 5
    enabled: bool = True


class PromptPatch(BaseModel):
    text: str | None = None
    source_url: str | None = None
    tags: list[str] | None = None
    score: int | None = None
    enabled: bool | None = None


class PromptImport(BaseModel):
    items: list[dict] = []


@v1.get("")
def prompts_list(page: int = 1, per_page: int = 20, tag: str = ""):
    return promptlib.list_all(page, per_page, tag)


@v1.post("", status_code=201)
def prompts_create(req: PromptCreate):
    try:
        item = promptlib.add(req.text, req.source_url, req.tags, req.score, req.enabled)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "code": "invalid_prompt"}, status_code=400)
    return JSONResponse(item, status_code=201, headers={"Location": "/api/v1/prompts/" + item["id"]})


# 静态路径必须在 /{item_id} 之前，否则会被当成 id 查数据库
@v1.get("/effective")
def prompts_effective():
    items = promptlib.select(config.PROMPT_LIBRARY_TOP_N)
    return {
        "items": items,
        "injection": promptlib.build_injection(config.PROMPT_LIBRARY_TOP_N),
        "enabled": config.PROMPT_LIBRARY_INJECT,
        "top_n": config.PROMPT_LIBRARY_TOP_N,
    }


@v1.get("/export")
def prompts_export():
    return JSONResponse(
        json.loads(promptlib.export_json()),
        headers={"Content-Disposition": 'attachment; filename="prompt-library.json"'},
    )


@v1.post("/import", status_code=201)
def prompts_import(req: PromptImport):
    try:
        added = promptlib.import_json(json.dumps(req.items, ensure_ascii=False))
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "code": "invalid_json"}, status_code=400)
    return JSONResponse({"imported": len(added), "items": added}, status_code=201)


@v1.get("/{item_id}")
def prompts_get(item_id: str):
    item = promptlib.get(item_id)
    if not item:
        return JSONResponse({"error": "找不到这条提示词"}, status_code=404)
    return item


@v1.patch("/{item_id}")
def prompts_patch(item_id: str, req: PromptPatch):
    fields = {k: v for k, v in req.model_dump().items() if v is not None}
    try:
        return promptlib.update(item_id, **fields)
    except KeyError:
        return JSONResponse({"error": "找不到这条提示词"}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "code": "invalid_prompt"}, status_code=400)


@v1.delete("/{item_id}", status_code=204)
def prompts_delete(item_id: str):
    if not promptlib.delete(item_id):
        return JSONResponse({"error": "找不到这条提示词"}, status_code=404)
    return Response(status_code=204)
