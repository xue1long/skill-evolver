"""
atom_ops.py - 原子操作执行器

所有 evolve.yaml 修改必须经过此模块。流程：
  预算校验 → 加载配置（ruamel.yaml 保留注释）
    → 白名单校验 → Git snapshot
    → 执行 JSON Pointer 操作 → Schema 校验
    → 写回文件 → 写审计 → 增加预算计数

PoC 阶段 3 实现完整版本（mcp_server.py 的 stub 改为调用本模块）。
"""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from ruamel.yaml import YAML
except ImportError:
    print("[ERROR] ruamel.yaml required. Run: python -m pip install ruamel.yaml", file=sys.stderr)
    sys.exit(1)

try:
    from jsonschema import validate, ValidationError
except ImportError:
    print("[ERROR] jsonschema required.", file=sys.stderr)
    sys.exit(1)


# ============================================================
# 路径常量
# ============================================================
HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
SCHEMA_DIR = EVO_HOME / "evolve_engine" / "schemas"
RESOURCES_DIR = EVO_HOME / "resources"
AUDIT_LOG = RESOURCES_DIR / "audit_log.jsonl"


class AtomicOpsError(Exception):
    """原子操作执行失败"""


class BudgetExceededError(AtomicOpsError):
    """预算超限"""


class WhitelistError(AtomicOpsError):
    """白名单校验失败"""


class SchemaError(AtomicOpsError):
    """Schema 校验失败"""


# ============================================================
# 辅助函数
# ============================================================
def _load_yaml_preserve(path: Path):
    """用 ruamel.yaml 加载，保留注释和格式"""
    y = YAML()
    y.preserve_quotes = True
    with path.open("r", encoding="utf-8") as f:
        return y.load(f)


def _dump_yaml_preserve(obj, path: Path) -> None:
    """用 ruamel.yaml 写回，保留注释和格式"""
    y = YAML()
    y.preserve_quotes = True
    with path.open("w", encoding="utf-8") as f:
        y.dump(obj, f)


def _ruamel_to_dict(obj) -> Any:
    """ruamel 对象转普通 dict（用于 jsonschema 校验）"""
    if hasattr(obj, "items"):
        return {k: _ruamel_to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_ruamel_to_dict(x) for x in obj]
    return obj


def _load_schema(name: str) -> dict:
    p = SCHEMA_DIR / name
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gen_iter_id() -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = str(datetime.now().microsecond // 1000)[-4:].zfill(4)
    return f"iter_{ts}_{suffix}"


def _write_audit(entry: dict) -> None:
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _decode_pointer(pointer: str) -> list[str]:
    """RFC 6901 JSON Pointer 解码"""
    if not pointer.startswith("/"):
        raise ValueError(f"pointer must start with /: {pointer}")
    return [p.replace("~1", "/").replace("~0", "~") for p in pointer.split("/")[1:]]


def _get_by_pointer(obj: Any, pointer: str) -> Any:
    parts = _decode_pointer(pointer)
    cur = obj
    for p in parts:
        if isinstance(cur, list):
            cur = cur[int(p)]
        else:
            cur = cur[p]
    return cur


def _set_by_pointer(obj: Any, pointer: str, value: Any) -> None:
    parts = _decode_pointer(pointer)
    cur = obj
    for p in parts[:-1]:
        cur = cur[p] if not isinstance(cur, list) else cur[int(p)]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _append_by_pointer(obj: Any, pointer: str, value: Any) -> None:
    """数组追加（若不存在则创建）"""
    cur = _get_by_pointer(obj, pointer)
    if cur is None:
        # 父路径创建空数组
        parts = _decode_pointer(pointer)
        parent = obj
        for p in parts[:-1]:
            parent = parent[p] if not isinstance(parent, list) else parent[int(p)]
        parent[parts[-1]] = [value]
    else:
        cur.append(value)


def _is_in_whitelist(config: Any, pointer: str) -> bool:
    ev_points = config["meta"].get("evolvable_points", []) if "meta" in config else []
    for p in ev_points:
        if p.get("pointer") == pointer:
            return True
    return False


def _check_budget(config: dict) -> None:
    """检查预算；超额抛 BudgetExceededError"""
    budget = config.get("meta", {}).get("evolution_budget", {})
    monthly_limit = budget.get("monthly_limit", 999)
    used = budget.get("used_this_month", 0)
    if used >= monthly_limit:
        raise BudgetExceededError(
            f"monthly_limit reached: {used}/{monthly_limit}"
        )


def _inc_budget(skill_dir: Path) -> None:
    """增加预算计数（直接修改 evolve.yaml 中的 used_this_month）"""
    cfg_path = skill_dir / "evolve.yaml"
    config = _load_yaml_preserve(cfg_path)
    if "evolution_budget" in config["meta"]:
        config["meta"]["evolution_budget"]["used_this_month"] = (
            config["meta"]["evolution_budget"].get("used_this_month", 0) + 1
        )
        _dump_yaml_preserve(config, cfg_path)


# ============================================================
# Git 操作
# ============================================================
def _git_snapshot(skill_id: str) -> str:
    """创建快照并打 tag，返回 tag 名"""
    skill_dir = SKILL_ROOT / skill_id
    if not (skill_dir / ".git").exists():
        # 静默初始化（不影响业务）
        subprocess.run(
            ["git", "init", "-q"],
            cwd=str(skill_dir),
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "skill-evolver@local"],
            cwd=str(skill_dir),
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "skill-evolver"],
            cwd=str(skill_dir),
            check=False,
            capture_output=True,
        )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 加 6 hex 随机后缀避免 tag 名冲突
    rand_suffix = secrets.token_hex(3)
    tag = f"snapshot-{skill_id}-{timestamp}-{rand_suffix}"

    # 添加并提交所有变更
    add_result = subprocess.run(
        ["git", "add", "-A"], cwd=str(skill_dir), capture_output=True,
    )
    commit_result = subprocess.run(
        ["git", "commit", "-m", f"snapshot before evolve {timestamp}",
         "--allow-empty"],
        cwd=str(skill_dir), capture_output=True,
    )
    tag_result = subprocess.run(
        ["git", "tag", tag], cwd=str(skill_dir), capture_output=True,
    )
    if tag_result.returncode != 0:
        # 调试：打印 stderr
        print(f"[atom_ops] git tag failed: {tag_result.stderr.decode('utf-8', errors='replace')}", file=sys.stderr)
        raise subprocess.CalledProcessError(tag_result.returncode, tag_result.args, tag_result.stdout, tag_result.stderr)
    return tag


def _git_restore(skill_id: str, tag: str) -> None:
    """回滚到指定 tag"""
    skill_dir = SKILL_ROOT / skill_id
    subprocess.run(
        ["git", "reset", "--hard", tag],
        cwd=str(skill_dir), check=True, capture_output=True,
    )


# ============================================================
# 主入口
# ============================================================
def execute_op(
    skill_id: str,
    op: dict,
    evidence_log_ids: list[str],
    counterfactual: str,
    risk_level: str = "low",
    dry_run: bool = False,
) -> dict:
    """执行单个原子操作

    Args:
        skill_id: 业务 Skill ID
        op: {"pointer": "/...", "op": "SET|APPEND|REMOVE_BY_ID|SET_ENABLED", "value": ...}
        evidence_log_ids: 证据日志 ID 列表
        counterfactual: 反事实结论
        risk_level: low | medium | high
        dry_run: True 则只校验不写回

    Returns:
        {"status": "success", "backup_tag": ..., "new_value": ...}
        或失败时抛 AtomicOpsError
    """
    iter_id = _gen_iter_id()
    pointer = op.get("pointer", "")
    op_type = op.get("op", "")

    skill_dir = SKILL_ROOT / skill_id
    cfg_path = skill_dir / "evolve.yaml"

    if not cfg_path.exists():
        raise AtomicOpsError(f"evolve.yaml not found for {skill_id}")

    # 1. 加载配置 + 预算校验
    config = _load_yaml_preserve(cfg_path)
    _check_budget(_ruamel_to_dict(config))

    # 2. 白名单校验
    if not _is_in_whitelist(config, pointer):
        _write_audit({
            "time": _now_iso(), "skill_id": skill_id, "iter_id": iter_id,
            "action": "evolve", "op": f"REJECTED {op_type} {pointer}",
            "evidence_log_ids": evidence_log_ids, "result": "failure",
            "error_code": "B01",
        })
        raise WhitelistError(f"pointer '{pointer}' not in evolvable_points whitelist")

    # 3. Git snapshot（dry_run 时跳过）
    backup_tag = None
    if not dry_run:
        backup_tag = _git_snapshot(skill_id)

    try:
        # 4. 执行修改
        if op_type == "SET":
            _set_by_pointer(config, pointer, op["value"])
        elif op_type == "APPEND":
            _append_by_pointer(config, pointer, op["value"])
        elif op_type == "REMOVE_BY_ID":
            arr = _get_by_pointer(config, pointer)
            target_id = op.get("value")
            if not isinstance(arr, list):
                raise AtomicOpsError(f"REMOVE_BY_ID requires array: {pointer}")
            new_arr = [x for x in arr if x.get("prompt_id") != target_id]
            _set_by_pointer(config, pointer, new_arr)
        elif op_type == "SET_ENABLED":
            arr = _get_by_pointer(config, pointer)
            target_id = op.get("target_id")
            enabled = op.get("value")
            found = False
            for item in arr:
                if item.get("prompt_id") == target_id:
                    item["enabled"] = enabled
                    found = True
                    break
            if not found:
                raise AtomicOpsError(f"prompt_id not found: {target_id}")
        else:
            raise AtomicOpsError(f"unknown op type: {op_type}")

        # 5. Schema 校验
        schema = _load_schema("skill_config.json")
        if schema:
            validate(_ruamel_to_dict(config), schema)

        # 6. 写回文件（dry_run 时跳过）
        if not dry_run:
            _dump_yaml_preserve(config, cfg_path)
            _inc_budget(skill_dir)

        # 7. 写审计
        if not dry_run:
            _write_audit({
                "time": _now_iso(), "skill_id": skill_id, "iter_id": iter_id,
                "action": "evolve",
                "op": f"{op_type} {pointer} = {op.get('value')}",
                "evidence_log_ids": evidence_log_ids, "result": "success",
                "error_code": None,
            })

        new_value = _get_by_pointer(config, pointer)
        return {
            "status": "success",
            "iter_id": iter_id,
            "backup_tag": backup_tag,
            "dry_run": dry_run,
            "new_value": str(new_value),
        }

    except Exception as e:
        # 回滚
        if backup_tag and not dry_run:
            try:
                _git_restore(skill_id, backup_tag)
            except Exception:
                pass
        _write_audit({
            "time": _now_iso(), "skill_id": skill_id, "iter_id": iter_id,
            "action": "evolve", "op": f"FAILED {op_type} {pointer}",
            "evidence_log_ids": evidence_log_ids, "result": "rolled_back",
            "error_code": "E01" if isinstance(e, SchemaError) else "D01",
        })
        raise AtomicOpsError(f"execute failed (rolled back): {e}") from e


if __name__ == "__main__":
    # 自检：dry-run SET 操作
    print("=== atom_ops self-test (dry-run) ===")
    try:
        result = execute_op(
            skill_id="auto_ppt_builder",
            op={"pointer": "/evolvable_section/runtime_params/timeout_seconds",
                "op": "SET", "value": 99},
            evidence_log_ids=["rec_test_000000_aaaaaa"],
            counterfactual="dry-run test",
            risk_level="low",
            dry_run=True,
        )
        print("OK:", result)
    except Exception as e:
        print("FAIL:", e)
        sys.exit(1)