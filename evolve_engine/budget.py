"""
budget.py - 预算管理独立模块

读取 ~/.claude/skills/<skill_id>/evolve.yaml 中的 evolution_budget 段，
提供 check_budget / inc_used / reset_monthly_if_due / summary。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"


def _skill_dir(skill_id: str) -> Path:
    return SKILL_ROOT / skill_id


def _evolve_yaml(skill_id: str) -> Path:
    return _skill_dir(skill_id) / "evolve.yaml"


def _load_config(skill_id: str) -> dict:
    p = _evolve_yaml(skill_id)
    if not p.exists():
        return {}
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}


def _save_config(skill_id: str, config: dict) -> None:
    p = _evolve_yaml(skill_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _budget_section(config: dict) -> dict:
    """读取 meta.evolution_budget 段，不存在则返回空 dict"""
    if not config:
        return {}
    return config.get("meta", {}).get("evolution_budget", {}) or {}


def _ensure_budget_section(config: dict) -> dict:
    """确保 evolution_budget 段存在（写入用），返回该段引用"""
    config.setdefault("meta", {})
    config["meta"].setdefault("evolution_budget", {})
    return config["meta"]["evolution_budget"]


def _today_utc() -> datetime:
    return datetime.now(timezone.utc)


def check_budget(skill_id: str) -> dict:
    """检查预算。

    Returns:
        {"ok": bool, "remaining": int, "reason": str,
         "monthly_limit": int, "monthly_used": int,
         "rollback_limit": int, "rollback_used": int}
    """
    config = _load_config(skill_id)
    budget = _budget_section(config)

    monthly_limit = int(budget.get("monthly_limit", 999))
    monthly_used = int(budget.get("used_this_month", 0))
    rollback_limit = int(budget.get("rollback_limit", 10))
    rollback_used = int(budget.get("rollback_used_this_month", 0))

    if monthly_used >= monthly_limit:
        return {
            "ok": False,
            "remaining": 0,
            "reason": f"monthly_limit reached: {monthly_used}/{monthly_limit}",
            "monthly_limit": monthly_limit,
            "monthly_used": monthly_used,
            "rollback_limit": rollback_limit,
            "rollback_used": rollback_used,
        }
    if rollback_used >= rollback_limit:
        return {
            "ok": False,
            "remaining": max(monthly_limit - monthly_used, 0),
            "reason": f"rollback_limit reached: {rollback_used}/{rollback_limit}",
            "monthly_limit": monthly_limit,
            "monthly_used": monthly_used,
            "rollback_limit": rollback_limit,
            "rollback_used": rollback_used,
        }

    return {
        "ok": True,
        "remaining": monthly_limit - monthly_used,
        "reason": "ok",
        "monthly_limit": monthly_limit,
        "monthly_used": monthly_used,
        "rollback_limit": rollback_limit,
        "rollback_used": rollback_used,
    }


def inc_used(skill_id: str, kind: str = "evolve") -> None:
    """增加预算计数。

    Args:
        skill_id: 业务 Skill ID
        kind: "evolve" | "rollback"
    """
    if kind not in ("evolve", "rollback"):
        raise ValueError(f"kind must be evolve|rollback, got {kind}")

    config = _load_config(skill_id)
    if not config:
        return  # 无配置则跳过

    budget = _ensure_budget_section(config)
    if kind == "evolve":
        budget["used_this_month"] = int(budget.get("used_this_month", 0)) + 1
    else:  # rollback
        budget["rollback_used_this_month"] = (
            int(budget.get("rollback_used_this_month", 0)) + 1
        )
    _save_config(skill_id, config)


def reset_monthly_if_due(skill_id: str) -> bool:
    """若到达 budget_reset_day，重置月度计数。

    Returns:
        True 表示本次执行了重置；False 表示未触发。
    """
    config = _load_config(skill_id)
    if not config:
        return False

    budget = _ensure_budget_section(config)
    reset_day = int(budget.get("budget_reset_day", 1))
    now = _today_utc()
    last_reset_iso = budget.get("last_reset_at")

    # 简化策略：当前自然月 != 上次重置月 或 今天已到 reset_day 且上次重置不在今天
    should_reset = False
    last_reset: datetime | None = None
    if isinstance(last_reset_iso, str):
        try:
            last_reset = datetime.fromisoformat(last_reset_iso)
            if last_reset.tzinfo is None:
                last_reset = last_reset.replace(tzinfo=timezone.utc)
        except ValueError:
            last_reset = None
    if last_reset is not None:
        if (now.year, now.month) != (last_reset.year, last_reset.month):
            should_reset = now.day >= reset_day
    else:
        should_reset = now.day >= reset_day

    if not should_reset:
        return False

    budget["used_this_month"] = 0
    budget["rollback_used_this_month"] = 0
    budget["last_reset_at"] = now.isoformat()
    _save_config(skill_id, config)
    return True


def summary() -> dict:
    """汇总所有 Skill 的预算使用情况。

    Returns:
        {"<skill_id>": {"monthly_used": N, "monthly_limit": M, ...}, ...}
    """
    out: dict[str, Any] = {}
    if not SKILL_ROOT.exists():
        return out
    for d in SKILL_ROOT.iterdir():
        if not d.is_dir():
            continue
        if d.name == "skill-evolver":
            continue
        cfg = _load_config(d.name)
        if not cfg:
            continue
        b = _budget_section(cfg)
        if not b:
            continue
        out[d.name] = {
            "monthly_used": int(b.get("used_this_month", 0)),
            "monthly_limit": int(b.get("monthly_limit", 999)),
            "rollback_used": int(b.get("rollback_used_this_month", 0)),
            "rollback_limit": int(b.get("rollback_limit", 10)),
            "budget_reset_day": int(b.get("budget_reset_day", 1)),
            "last_reset_at": b.get("last_reset_at"),
        }
    return out


if __name__ == "__main__":
    # 简单自检：列出当前所有 Skill 预算
    import json
    print(json.dumps(summary(), ensure_ascii=False, indent=2))
    sys.exit(0)
