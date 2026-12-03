"""【V4】VLM 运行时：resolver 构建 + 两级缓存调用（一致性冻结的落地）。

缓存两级（V4 方案 §6/§4.2）：
- 工程级 WorkbenchProject.vlm_cache（随 .sfeproj 持久化——重开工程零调用，
  一致性硬保证）；
- 全局可选 tasks/vlm_cache.json（跨工程复用，命中即用）。
Phase 0 实测结论（2026-10-15）：视觉任务 max_tokens=16384；定位/提取/判型类
关思考（快稳），判别类（P5）开思考——调用方按任务传 thinking。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..core.logger import get_logger
from ..semantics.vlm_cache import VLMCache, make_key

logger = get_logger("vlm.runtime")

VISION_MAX_TOKENS = 16384
VISION_TIMEOUT_S = 30      # 安全下限（GUI 绝不容许 27 分钟卡死）

# 【V4 批次1 §5.5】任务级超时分派：定位/提取/判型关思考 30s；P5 判别开思考
# 必须 180s（Phase 0 实测：思考模式下 60s 都会超时，统一 30s = autofix 判别
# 系统性超时）。verify 的 180s 在后台线程执行，不影响 GUI 主线程。
TASK_TIMEOUTS = {
    "classify": 30,      # 判型（禁思考）
    "propose": 30,       # 提点（禁思考）
    "axis_ticks": 30,    # 读刻度（禁思考）
    "verify": 180,       # 判别（开思考，后台线程）
    "table_structure": 120,  # 多级表的逐框 ID 分配
    "default": 30,
}

# prompt 前缀 → 任务类型的显式映射。禁止 split 推断：实际 prompt_name 形如
# "P5-verify"/"P2b-propose"/"P1-axis-ticks"（autofix.py:62/101、classify.py:49、
# propose.py:156/279），split("-")[0] 得 "P5"/"P2b"/"P1"，必须显式建表才能对上
# TASK_TIMEOUTS 的键——漏表会整体静默失效、verify 永远拿不到 180s。
PROMPT_TASK = {
    "P1": "axis_ticks",
    "P2": "propose", "P2b": "propose", "P3": "propose", "P4": "propose",
    "P5": "verify",
    "P6": "classify",
    "P7": "default",
    "TableStructure": "table_structure",
}

_global_cache: Optional[VLMCache] = None


def task_of(prompt_name: str) -> str:
    task = PROMPT_TASK.get(prompt_name.split("-")[0])
    if task is None:
        logger.warning("prompt 未归档超时任务，落 default：%s", prompt_name)
        return "default"
    return task


def global_cache() -> VLMCache:
    global _global_cache
    if _global_cache is None:
        from ..core.config_manager import project_root
        _global_cache = VLMCache(project_root() / "tasks" / "vlm_cache.json")
    return _global_cache


def build_resolver(llm_cfg: dict, timeout_s: int | None = None):
    """构建视觉 resolver。timeout 穿透：task 级 timeout_s 覆盖全局
    VISION_TIMEOUT_S（测试可 monkeypatch 本函数）。"""
    from ..semantics.llm_resolver import LLMResolver

    cfg = dict(llm_cfg or {})
    effective = timeout_s or TASK_TIMEOUTS.get(
        cfg.get("_task_type", ""), TASK_TIMEOUTS["default"])
    cfg["timeout_s"] = effective
    resolver = LLMResolver.from_config(cfg)
    return resolver


def vlm_call(prompt_name: str, prompt_xml: str, prompt_version: str,
             image_png: bytes, llm_cfg: dict,
             project_cache: Optional[dict],
             meta: Optional[dict] = None,
             thinking: str = "disabled",
             max_tokens: int = VISION_MAX_TOKENS) -> Optional[dict]:
    """带两级缓存的 VLM 调用。命中任意缓存 → 零网络；未命中 → 调用并写回两级。

    返回解析后的 dict；调用/解析失败返回 None（调用方自行降级，绝不抛出）。
    """
    resolver = build_resolver(llm_cfg,
                              timeout_s=TASK_TIMEOUTS[task_of(prompt_name)])
    if not resolver.enabled:
        return None
    key = make_key(resolver._base_url, resolver._model, prompt_version,
                   prompt_xml, image_png, max_tokens=max_tokens,
                   thinking=thinking)
    if project_cache is not None and key in project_cache:
        return project_cache[key]
    gcache = global_cache()
    hit = gcache.get(key)
    if hit is not None:
        if project_cache is not None:
            project_cache[key] = hit
        return hit
    from app.core.task_feedback import TaskCancelled, check_stop
    try:
        check_stop()
        data = resolver._chat_json(prompt_xml, image_png=image_png,
                                   max_tokens=max_tokens,
                                   disable_thinking=(thinking == "disabled"))
    except TaskCancelled:
        raise
    except Exception as exc:  # 网络/解析异常一律降级不抛
        logger.warning("VLM 调用失败（%s %s）：%s", prompt_name, thinking, exc)
        return None
    if data is None:
        return None
    check_stop()
    gcache.put(key, data, meta={"prompt": prompt_name, "thinking": thinking,
                                **(meta or {})})
    if project_cache is not None:
        project_cache[key] = data
    return data
