"""
monitor.py - 监控埋点模块

业务 Skill 在每次执行完成后调用 log_run() 记录一次调用。
写入 ~/.claude/skills/<skill_id>/monitor_log.jsonl（JSONL 格式追加）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from jsonschema import validate, ValidationError
except ImportError:
    print("[ERROR] jsonschema required. Run: python -m pip install jsonschema", file=sys.stderr)
    sys.exit(1)


# ============================================================
# 路径常量
# ============================================================
HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
SCHEMA_DIR = EVO_HOME / "evolve_engine" / "schemas"

# PII 脱敏：写入前清洗
SENSITIVE_KEY_PATTERNS = [
    re.compile(r"api[_-]?key", re.IGNORECASE),
    re.compile(r"password", re.IGNORECASE),
    re.compile(r"secret", re.IGNORECASE),
    re.compile(r"token", re.IGNORECASE),
    re.compile(r"credential", re.IGNORECASE),
]
EMAIL_PATTERN = re.compile(r"[\w.-]+@[\w.-]+")


def _sanitize(obj: Any) -> Any:
    """递归脱敏 PII"""
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if any(p.search(k) for p in SENSITIVE_KEY_PATTERNS) else _sanitize(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, str):
        return EMAIL_PATTERN.sub("[EMAIL]", obj)
    return obj


def _hash_obj(obj: Any) -> str:
    if obj is None:
        return ""
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


_counter = 0


def _gen_record_id() -> str:
    """生成全局唯一的 record_id。

    格式：rec_YYYYMMDDHHMMSS_<6 hex>

    唯一性保证（不依赖外部状态）：
    - 时间戳精确到微秒（datetime.now() 微秒部分）
    - 进程内 nonlocal 计数器兜底（防止同微秒碰撞）
    - md5(ts + microsecond + counter) 取前 6 hex
    """
    global _counter
    now = datetime.now()
    ts = now.strftime("%Y%m%d%H%M%S")
    micro = f"{now.microsecond:06d}"
    _counter += 1
    cnt = f"{_counter:08d}"
    suffix = hashlib.md5(f"{ts}{micro}{cnt}".encode()).hexdigest()[:6]
    return f"rec_{ts}_{suffix}"


def _monitor_log_path(skill_id: str) -> Path:
    return SKILL_ROOT / skill_id / "monitor_log.jsonl"


def _load_schema() -> dict:
    schema_path = SCHEMA_DIR / "run_record.json"
    if not schema_path.exists():
        return {}
    try:
        return json.loads(schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def log_run(
    skill_id: str,
    status: str,
    duration_ms: int | None = None,
    input_data: Any = None,
    output_data: Any = None,
    error_code: str | None = None,
    error_msg: str | None = None,
    reasoning_chain: str | None = None,
    token_usage: dict | None = None,
    user_feedback: dict | None = None,
) -> str:
    """记录一次 Skill 调用到 monitor_log.jsonl

    Args:
        skill_id: 业务 Skill ID
        status: success | failure | timeout | exception
        duration_ms: 执行耗时
        input_data: 输入数据（会自动哈希 + 脱敏）
        output_data: 输出数据（会自动哈希 + 脱敏）
        error_code: 标准化错误码
        error_msg: 错误描述
        reasoning_chain: LLM 响应中的 <thinking> 内容
        token_usage: {"input": int, "output": int}
        user_feedback: {"rating": 1-5, "comment": str}

    Returns:
        record_id（rec_YYYYMMDDHHMMSS_xxxxxx 格式）
    """
    record = {
        "record_id": _gen_record_id(),
        "skill_id": skill_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
    }
    if duration_ms is not None:
        record["duration_ms"] = duration_ms
    if input_data is not None:
        record["input_hash"] = _hash_obj(_sanitize(input_data))
    if output_data is not None:
        record["output_hash"] = _hash_obj(_sanitize(output_data))
    if error_code:
        record["error_code"] = error_code
    if error_msg:
        record["error_msg"] = str(error_msg)[:500]
    if reasoning_chain:
        record["reasoning_chain"] = reasoning_chain[:2000]
    if token_usage:
        record["token_usage"] = token_usage
    if user_feedback:
        record["user_feedback"] = user_feedback

    # Schema 校验（不阻塞写入）
    schema = _load_schema()
    if schema:
        try:
            validate(record, schema)
        except ValidationError as e:
            print(f"[monitor] schema warning: {e.message}", file=sys.stderr)

    # 追加写入
    log_path = _monitor_log_path(skill_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    return record["record_id"]


def read_recent(skill_id: str, n: int = 10) -> list[dict]:
    """读取最近 N 条记录（按文件末尾）"""
    log_path = _monitor_log_path(skill_id)
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8").splitlines()
    records = []
    for line in lines[-n:]:
        line = line.strip()
        if line:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


def compute_stats(records: list[dict]) -> dict:
    """聚合统计"""
    if not records:
        return {"empty": True, "total": 0}
    total = len(records)
    success = sum(1 for r in records if r.get("status") == "success")
    failure = sum(1 for r in records if r.get("status") == "failure")
    timeout = sum(1 for r in records if r.get("status") == "timeout")
    exception = sum(1 for r in records if r.get("status") == "exception")
    durations = [r.get("duration_ms", 0) for r in records if "duration_ms" in r]
    return {
        "total": total,
        "success": success,
        "failure": failure,
        "timeout": timeout,
        "exception": exception,
        "success_rate": round(success / total, 3) if total > 0 else 0.0,
        "avg_duration_ms": round(sum(durations) / len(durations)) if durations else 0,
        "max_duration_ms": max(durations) if durations else 0,
    }


if __name__ == "__main__":
    # 简单自检
    rid = log_run(
        skill_id="__monitor_self_test__",
        status="success",
        duration_ms=10,
        input_data={"test": True, "api_key": "should_be_redacted"},
        output_data={"result": "ok", "user_email": "test@example.com"},
    )
    print(f"logged: {rid}")
    print("stats:", compute_stats(read_recent("__monitor_self_test__", n=5)))
    # 清理
    (_monitor_log_path("__monitor_self_test__")).unlink(missing_ok=True)