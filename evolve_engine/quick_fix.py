"""
quick_fix.py - 快速通道引擎

无 LLM 调用。基于 monitor_log 最近 N 条记录 + quick_fix_rules 规则匹配，
匹配成功后构造操作原语返回。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

# 使用 monitor 模块的辅助函数
sys.path.insert(0, str(Path.home() / ".claude" / "skills" / "skill-evolver"))
from evolve_engine.monitor import read_recent, compute_stats  # noqa: E402


HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"


# ============================================================
# 简单条件表达式求值器
# ============================================================
def _eval_simple_condition(condition: str, stats: dict, params: dict) -> bool:
    """
    支持的语法（简化版）：
      - last_N_runs.timeout_count >= K
      - last_N_runs.success_rate >= X
      - max_retry > K  (基于当前 params)
    """
    cond = condition.strip()

    # last_N_runs.X >= K
    m = re.match(
        r"last_(\d+)_runs\.(\w+)\s*(>=|<=|>|<|==|!=)\s*([\d.]+)",
        cond,
    )
    if m:
        n = int(m.group(1))
        key = m.group(2)
        op = m.group(3)
        threshold = float(m.group(4))

        # 从 stats 推断（注意：stats 是基于最近 N 条的，调用方控制 N）
        if key in stats:
            actual = stats[key]
            return _compare(actual, op, threshold)

        # 复杂 key（如 last_5_runs.timeout_count）
        if key == "timeout_count":
            return _compare(stats.get("timeout", 0), op, threshold)
        if key == "success_count":
            return _compare(stats.get("success", 0), op, threshold)
        if key == "failure_count":
            return _compare(stats.get("failure", 0), op, threshold)
        if key == "success_rate":
            return _compare(stats.get("success_rate", 0), op, threshold)

    # max_retry > K（基于当前参数）
    m = re.match(r"max_retry\s*(>=|<=|>|<|==|!=)\s*([\d.]+)", cond)
    if m:
        op = m.group(1)
        threshold = float(m.group(2))
        actual = params.get("max_retry", 0)
        return _compare(actual, op, threshold)

    return False


def _compare(actual: float, op: str, threshold: float) -> bool:
    if op == ">=": return actual >= threshold
    if op == "<=": return actual <= threshold
    if op == ">": return actual > threshold
    if op == "<": return actual < threshold
    if op == "==": return actual == threshold
    if op == "!=": return actual != threshold
    return False


def _resolve_value_expression(expr: str, current_value: Any) -> Any:
    """
    解析 value 表达式，支持：
      - "current * 1.3, capped at 300"
      - "current - 1"
      - 数值字面量
    """
    expr = expr.strip()

    if re.match(r"^-?\d+(\.\d+)?$", expr):
        # 数值字面量
        return float(expr) if "." in expr else int(expr)

    if "current * " in expr:
        m = re.search(r"current\s*\*\s*([\d.]+)", expr)
        if m:
            factor = float(m.group(1))
            new_val = current_value * factor
            # capped at N
            cap_m = re.search(r"capped at\s+(\d+)", expr)
            if cap_m:
                cap = int(cap_m.group(1))
                new_val = min(new_val, cap)
            return int(new_val) if new_val == int(new_val) else new_val

    if "current - " in expr:
        m = re.search(r"current\s*-\s*(\d+)", expr)
        if m:
            return current_value - int(m.group(1))

    if "current + " in expr:
        m = re.search(r"current\s*\+\s*(\d+)", expr)
        if m:
            return current_value + int(m.group(1))

    # 默认返回表达式原文
    return expr


# ============================================================
# 主入口
# ============================================================
def try_quick_fix(skill_id: str, lookback: int = 10) -> dict | None:
    """
    尝试匹配 quick_fix_rules，返回首个匹配项的操作原语。

    Args:
        skill_id: 业务 Skill ID
        lookback: 读取最近 N 条记录

    Returns:
        {"rule_id": "qf1", "operation": {...}, "diagnosis": "..."}
        或 None（无匹配）
    """
    import yaml

    cfg_path = SKILL_ROOT / skill_id / "evolve.yaml"
    if not cfg_path.exists():
        return None

    config = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))

    rules = config.get("meta", {}).get("quick_fix_rules", [])
    if not rules:
        return None

    records = read_recent(skill_id, n=lookback)
    if len(records) < 3:
        return None

    stats = compute_stats(records)
    params = config.get("evolvable_section", {}).get("runtime_params", {})

    for rule in rules:
        try:
            if _eval_simple_condition(rule["condition"], stats, params):
                # 计算 value
                pointer = rule["action"]["pointer"]
                expr = rule["action"].get("value", "")
                current = params.get(pointer.split("/")[-1])
                new_value = _resolve_value_expression(expr, current)

                return {
                    "rule_id": rule["id"],
                    "diagnosis": (
                        f"快速通道匹配规则 {rule['id']}（{rule['condition']}），"
                        f"建议 {rule['action']['op']} {pointer} = {new_value}"
                    ),
                    "operation": {
                        "pointer": pointer,
                        "op": rule["action"]["op"],
                        "value": new_value,
                    },
                    "evidence_log_ids": [
                        r["record_id"] for r in records[-5:] if "record_id" in r
                    ],
                    "counterfactual": (
                        f"如果不应用此规则，{stats.get('timeout', 0)} 次 timeout 问题将持续"
                    ),
                    "confidence": 0.85,  # 快速通道默认高 confidence
                }
        except Exception:
            continue

    return None


if __name__ == "__main__":
    # 自检
    import json
    result = try_quick_fix("auto_ppt_builder")
    if result:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("No quick fix matched.")