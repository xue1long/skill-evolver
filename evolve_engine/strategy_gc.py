"""
strategy_gc.py - 策略池垃圾回收（归档而非删除）

扫描 resources/strategy_pool.json 中 last_used 超过 180 天且 evidence_count < 2
的策略，标记 archived=true 后写入 resources/archive/archived_YYYYMMDD.json。
可被人工 revive 恢复。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from jsonschema import validate, ValidationError
except ImportError:
    print("[ERROR] jsonschema required.", file=sys.stderr)
    sys.exit(1)


HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"
ARCHIVE_DIR = RESOURCES_DIR / "archive"
SCHEMA_DIR = EVO_HOME / "evolve_engine" / "schemas"

POOL_PATH = RESOURCES_DIR / "strategy_pool.json"
GC_DAYS = 180
MIN_EVIDENCE = 2


def _load_schema() -> dict:
    p = SCHEMA_DIR / "strategy.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _load_pool() -> list[dict]:
    """读取 strategy_pool.json；不存在返回空 list"""
    if not POOL_PATH.exists():
        return []
    try:
        data = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "strategies" in data:
        return list(data["strategies"])
    return []


def _save_pool(strategies: list[dict]) -> None:
    """写回 strategy_pool.json（按 schema 校验）"""
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    schema = _load_schema()
    if schema:
        for s in strategies:
            try:
                validate(s, schema)
            except ValidationError as e:
                print(
                    f"[strategy_gc] schema warning for {s.get('strategy_id')}: {e.message}",
                    file=sys.stderr,
                )
    POOL_PATH.write_text(
        json.dumps(strategies, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _is_eligible(s: dict, now: datetime) -> bool:
    """判断策略是否应归档"""
    if s.get("archived") is True:
        return False  # 已归档
    evidence = int(s.get("evidence_count", 0))
    if evidence >= MIN_EVIDENCE:
        return False
    last_used = _parse_dt(s.get("last_used") or s.get("create_time"))
    if last_used is None:
        return False
    if now - last_used < timedelta(days=GC_DAYS):
        return False
    return True


def _archive_filename(now: datetime) -> str:
    return f"archived_{now.strftime('%Y%m%d')}.json"


def _archive_path(now: datetime) -> Path:
    return ARCHIVE_DIR / _archive_filename(now)


def _append_to_archive(strategies: list[dict], now: datetime) -> Path:
    """追加到当天归档文件（按 strategy_id 去重，保留已存在的旧条目）"""
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    path = _archive_path(now)

    existing: list[dict] = []
    existing_ids: set[str] = set()
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, list):
                existing = []
        except json.JSONDecodeError:
            existing = []
        existing_ids = {e.get("strategy_id") for e in existing}

    for s in strategies:
        sid = s.get("strategy_id")
        if sid and sid not in existing_ids:
            existing.append(s)
            existing_ids.add(sid)

    path.write_text(
        json.dumps(existing, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def run_gc() -> dict:
    """执行 GC 扫描与归档。

    Returns:
        {"scanned": N, "archived": K, "skipped": M, "archive_path": "..."}
    """
    pool = _load_pool()
    if not pool:
        return {
            "scanned": 0,
            "archived": 0,
            "skipped": 0,
            "archive_path": None,
            "reason": "empty_pool",
        }

    now = datetime.now(timezone.utc)
    to_archive: list[dict] = []
    remaining: list[dict] = []

    for s in pool:
        if _is_eligible(s, now):
            archived = dict(s)
            archived["archived"] = True
            archived["archive_reason"] = (
                f"unused >{GC_DAYS}d, refs <{MIN_EVIDENCE}"
            )
            if "last_used" not in archived and "create_time" in archived:
                archived["last_used"] = archived["create_time"]
            to_archive.append(archived)
            remaining.append(archived)  # 主池保留，标记为 archived
        else:
            remaining.append(s)

    if not to_archive:
        return {
            "scanned": len(pool),
            "archived": 0,
            "skipped": 0,
            "archive_path": None,
        }

    archive_path = _append_to_archive(to_archive, now)
    _save_pool(remaining)

    return {
        "scanned": len(pool),
        "archived": len(to_archive),
        "skipped": len(pool) - len(to_archive),
        "archive_path": str(archive_path),
    }


def revive(archive_filename: str, strategy_id: str) -> bool:
    """从指定归档文件恢复策略到主池。

    Args:
        archive_filename: 归档文件名（不含路径），如 archived_20260629.json
        strategy_id: 要恢复的策略 ID

    Returns:
        True 恢复成功；False 未找到或恢复失败。
    """
    path = ARCHIVE_DIR / archive_filename
    if not path.exists():
        return False
    try:
        archive_data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    if not isinstance(archive_data, list):
        return False

    target = None
    for s in archive_data:
        if s.get("strategy_id") == strategy_id:
            target = s
            break
    if target is None:
        return False

    # 清除归档标记
    restored = dict(target)
    restored["archived"] = False
    restored.pop("archive_reason", None)

    pool = _load_pool()
    # 主池中如已存在同 ID，替换之；否则追加
    replaced = False
    for i, s in enumerate(pool):
        if s.get("strategy_id") == strategy_id:
            pool[i] = restored
            replaced = True
            break
    if not replaced:
        pool.append(restored)
    _save_pool(pool)
    return True


def list_archived() -> list[dict]:
    """列出所有归档文件中的策略。

    Returns:
        [{"strategy_id": "...", "archive_file": "archived_YYYYMMDD.json", ...}, ...]
    """
    if not ARCHIVE_DIR.exists():
        return []
    out: list[dict] = []
    for f in sorted(ARCHIVE_DIR.iterdir()):
        if not f.is_file() or not f.name.startswith("archived_") or not f.name.endswith(".json"):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if not isinstance(data, list):
            continue
        for s in data:
            entry = dict(s)
            entry["archive_file"] = f.name
            out.append(entry)
    return out


if __name__ == "__main__":
    import json as _json
    print(_json.dumps(run_gc(), ensure_ascii=False, indent=2))
