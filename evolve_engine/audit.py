"""
audit.py - 审计日志的查询与聚合工具

读取 resources/audit_log.jsonl（JSONL 格式），提供按 skill_id / action / 时间过滤
与统计能力。写入由 atom_ops 内部完成，本模块只读。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"
AUDIT_LOG = RESOURCES_DIR / "audit_log.jsonl"


def _load_all() -> list[dict]:
    """读取整份 audit_log.jsonl（按行解析）"""
    if not AUDIT_LOG.exists():
        return []
    out: list[dict] = []
    for line in AUDIT_LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.append(entry)
    return out


def _parse_since(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt


def query(
    skill_id: str | None = None,
    action: str | None = None,
    since: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """按条件过滤审计日志。

    Args:
        skill_id: 限定 Skill ID；None 不过滤
        action: evolve | rollback | absorb | archive；None 不过滤
        since: ISO 8601 时间串；只返回 time >= since 的条目
        limit: 最多返回条数（默认 100）

    Returns:
        匹配条目列表（按文件中出现顺序，尾部为最新）。
    """
    since_dt = _parse_since(since)
    results: list[dict] = []
    for entry in _load_all():
        if skill_id is not None and entry.get("skill_id") != skill_id:
            continue
        if action is not None and entry.get("action") != action:
            continue
        if since_dt is not None:
            t = _parse_since(entry.get("time"))
            if t is None or t < since_dt:
                continue
        results.append(entry)
        if len(results) >= limit:
            break
    return results


def last_n(n: int, skill_id: str | None = None) -> list[dict]:
    """返回最近 N 条审计记录（按文件顺序的尾部 N 条）。"""
    if n <= 0:
        return []
    all_entries = _load_all()
    if skill_id is not None:
        all_entries = [e for e in all_entries if e.get("skill_id") == skill_id]
    return all_entries[-n:]


def count_by_action(skill_id: str | None = None) -> dict:
    """统计各 action 类型的数量。"""
    out: dict[str, int] = {}
    for e in _load_all():
        if skill_id is not None and e.get("skill_id") != skill_id:
            continue
        a = e.get("action", "unknown")
        out[a] = out.get(a, 0) + 1
    return out


def success_rate(skill_id: str, since: str | None = None) -> float:
    """计算指定 Skill 的成功率（result=success 占比）。"""
    entries = query(skill_id=skill_id, since=since, limit=10_000_000)
    if not entries:
        return 0.0
    succ = sum(1 for e in entries if e.get("result") == "success")
    return round(succ / len(entries), 3)


def format_entry(entry: dict) -> str:
    """单条审计格式化（人类可读）。"""
    parts = [
        entry.get("time", "?"),
        f"[{entry.get('action', '?')}]",
        f"skill={entry.get('skill_id', '?')}",
        f"iter={entry.get('iter_id', '?')}",
    ]
    op = entry.get("op")
    if op:
        parts.append(f"op={op}")
    result = entry.get("result")
    if result:
        parts.append(f"result={result}")
    err = entry.get("error_code")
    if err:
        parts.append(f"err={err}")
    return " ".join(parts)


if __name__ == "__main__":
    # 自检
    s = summary_data = count_by_action()
    print("count_by_action:", json.dumps(s, ensure_ascii=False))
    print("total entries:", len(_load_all()))
    sys.exit(0)
