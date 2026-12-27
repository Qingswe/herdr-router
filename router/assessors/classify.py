"""Assess a task along the policy's dimensions.

Each dimension becomes one System One question (Jev on OpenCode Zen, or a
local Kev). The result is a probability distribution per dimension. When the
decision model is unreachable, keyword heuristics fill in the well-known
dimensions (difficulty, duration, task_type) with point estimates.
"""

from __future__ import annotations

import math
import re

from ..adapters.workspace import repo_signals
from ..core.assessment import Assessment, Overrides, parse_overrides, point
from ..core.policy import dimensions, levels_max
from . import registry
from .systemone import (SystemOneUnavailable, call_systemone, parse_systemone,
                        systemone_request)


# Keyword heuristics (fallback). Only know the dimension ids below.

_TYPE_WORDS = {
    "review": ["review", "code review", "审查", "审核", "评审", "检查一下", "看看有没有问题"],
    "bugfix": ["bug", "fix", "crash", "error", "exception", "broken", "regression",
               "修复", "报错", "崩溃", "异常", "失败", "不工作", "闪退"],
    "refactor": ["refactor", "rename", "migrate", "bulk", "replace all", "reformat",
                 "重构", "重命名", "改名", "迁移", "批量", "替换"],
    "test": ["test", "tests", "unit test", "coverage", "测试", "单测", "用例"],
    "docs": ["doc", "docs", "readme", "changelog", "文档", "注释", "说明"],
    "ui": ["ui", "css", "layout", "frontend", "component", "style",
           "界面", "样式", "布局", "前端", "组件", "页面", "按钮"],
    "research": ["explain", "why", "how does", "investigate", "research", "what is",
                 "解释", "为什么", "调研", "分析", "了解", "研究", "怎么回事"],
    "implement": ["implement", "add", "feature", "build", "create", "support",
                  "实现", "添加", "新增", "功能", "做一个", "写一个", "支持"],
}
_EASY_WORDS = ["typo", "rename", "format", "lint", "bump", "simple", "trivial", "one-line",
               "拼写", "错别字", "重命名", "改名", "格式化", "简单", "小改", "一行", "改个"]
_HARD_WORDS = ["architecture", "design", "race", "concurrency", "deadlock", "sync",
               "performance", "optimize", "security", "distributed", "network", "multiplayer",
               "memory leak", "intermittent", "rewrite", "protocol", "algorithm", "root cause",
               "架构", "设计", "竞态", "并发", "死锁", "同步", "性能", "优化", "安全", "分布式",
               "网络", "联机", "多人", "内存泄漏", "偶现", "原因不明", "重写", "协议", "算法", "疑难"]
_SHORT_WORDS = ["quick", "typo", "one-line", "this variable", "single",
                "快速", "一行", "这个变量", "单个", "一处", "看一下", "小改"]
_LONG_WORDS = ["all files", "entire", "whole", "across", "bulk", "migrate", "rewrite",
               "end-to-end", "system", "architecture", "every",
               "所有", "全部", "整个", "批量", "迁移", "重构", "重写", "系统", "完整",
               "端到端", "架构", "多个模块", "全面"]


def _hits(text: str, words: list[str]) -> list[str]:
    found = []
    for w in words:
        if w.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text):
                found.append(w)
        elif w in text:
            found.append(w)
    return found


def heuristic(task: str, policy: dict) -> Assessment:
    text = task.lower()
    by_id = {d["id"]: d for d in dimensions(policy)}
    easy, hard = _hits(text, _EASY_WORDS), _hits(text, _HARD_WORDS)
    short, long_ = _hits(text, _SHORT_WORDS), _hits(text, _LONG_WORDS)
    dists: dict = {}
    if (d := by_id.get("difficulty")) and d["type"] == "score":
        dists["difficulty"] = point(_clamp(1 + len(hard) - len(easy), levels_max(d)))
    if (d := by_id.get("duration")) and d["type"] == "score":
        extra = 1 if len(task) > 400 else 0
        dists["duration"] = point(_clamp(1 + len(long_) - len(short) + extra, levels_max(d)))
    type_hits: list[str] = []
    if (d := by_id.get("task_type")) and d["type"] == "choice":
        scores = {t: _hits(text, ws) for t, ws in _TYPE_WORDS.items() if t in d["options"]}
        best = max(scores, key=lambda t: len(scores[t]), default=None)
        if best and scores[best]:
            dists["task_type"] = {best: 1.0}
            type_hits = scores[best]
        elif "implement" in d["options"]:
            dists["task_type"] = {"implement": 1.0}
    signal = len(easy) + len(hard) + len(short) + len(long_)
    return Assessment(
        dists=dists, source="heuristic", confidence=round(min(0.9, 0.3 + 0.2 * signal), 2),
        details={"type_hits": type_hits, "easy": easy, "hard": hard, "short": short, "long": long_},
    )


# --------------------------------------------------------------------------
def _clamp(v: float, hi: float) -> float:
    return max(0, min(hi, v))


def bump(value: float, hi: float) -> float:
    """Round up a fractional score; step an integral one up by one."""
    up = math.ceil(value) if value != int(value) else value + 1
    return _clamp(up, hi)


def assess(task: str, policy: dict, overrides: Overrides | None = None,
           cwd: str | None = None, use_backend: bool = True) -> Assessment:
    overrides = overrides or Overrides()
    be = policy.get("backend", {})
    result: Assessment | None = None
    fallback_reason = None

    if use_backend and be.get("enabled", True):
        state = task
        if be.get("include_repo_signals", False):
            if signals := repo_signals(cwd):
                state = f"{signals}\n\nTask: {task}"
        try:
            # Resolve call_systemone from this module so tests and hosts can stub the transport.
            result = registry.assess_with_judge(state, policy, caller=call_systemone)
        except SystemOneUnavailable as e:
            fallback_reason = str(e)
    if result is None:
        result = heuristic(task, policy)
        if fallback_reason:
            result.details["systemone_error"] = fallback_reason
        # Point estimates carry no spread: lean toward the stronger agent when unsure.
        diff = next((d for d in dimensions(policy, "score") if d["id"] == "difficulty"), None)
        if (diff and "difficulty" in result.dists and "difficulty" not in overrides.dims
                and result.confidence < float(policy.get("scoring", {}).get("min_confidence", 0.35))):
            (lv,) = result.dists["difficulty"]
            result.dists["difficulty"] = point(bump(lv, levels_max(diff)))
            result.bumped = True

    if overrides.dims:
        for did, val in overrides.dims.items():
            result.dists[did] = point(float(val))
        result.source += "+override"
    if overrides.tokens:
        result.details["inline_overrides"] = overrides.tokens
    return result
