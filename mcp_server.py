"""
mcp_server.py - skill-evolver 的 FastMCP Server 入口

PoC 阶段 2 stub 版本：实现 5 个核心工具的最小可用版本
- read_skill_config:    读取 evolve.yaml
- read_monitor_log:     读取监控日志
- propose_evolution:    提交进化提案（含快速通道自动执行）
- run_regression:       跑回归测试（stub）
- search_similar_skills: 跨技能向量检索（stub）

启动方式：
    python -m skill_evolver.mcp_server
或：
    cd ~/.claude/skills/skill-evolver && python mcp_server.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    print("[ERROR] mcp SDK not installed. Run: python -m pip install mcp", file=sys.stderr)
    sys.exit(1)

try:
    import yaml
except ImportError:
    print("[ERROR] pyyaml not installed. Run: python -m pip install pyyaml", file=sys.stderr)
    sys.exit(1)

try:
    from jsonschema import validate, ValidationError
except ImportError:
    print("[ERROR] jsonschema not installed. Run: python -m pip install jsonschema", file=sys.stderr)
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
USER_REVIEW_QUEUE = RESOURCES_DIR / "user_review_queue.jsonl"


# ============================================================
# MCP Server 实例
# ============================================================
mcp = FastMCP("skill-evolver")


# ============================================================
# 内部辅助函数
# ============================================================
def _skill_dir(skill_id: str) -> Path:
    """获取业务 Skill 的目录"""
    return SKILL_ROOT / skill_id


def _evolve_yaml(skill_id: str) -> Path:
    return _skill_dir(skill_id) / "evolve.yaml"


def _monitor_log(skill_id: str) -> Path:
    return _skill_dir(skill_id) / "monitor_log.jsonl"


def _load_schema(name: str) -> dict:
    schema_path = SCHEMA_DIR / name
    if not schema_path.exists():
        return {}
    return json.loads(schema_path.read_text(encoding="utf-8"))


def _read_last_n_jsonl(path: Path, n: int) -> list[dict]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[-n:] if line.strip()]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gen_iter_id() -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = str(int(datetime.now().microsecond / 1000))[-4:].zfill(4)
    return f"iter_{ts}_{suffix}"


def _write_audit(entry: dict) -> None:
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _check_budget(skill_id: str, config: dict) -> dict:
    """检查进化预算，返回 {'ok': bool, 'reason': str}"""
    budget = config.get("meta", {}).get("evolution_budget", {})
    monthly_limit = budget.get("monthly_limit", 10)
    rollback_limit = budget.get("rollback_limit", 3)
    used = budget.get("used_this_month", 0)
    rollback_used = budget.get("rollback_used", 0)

    if used >= monthly_limit:
        return {"ok": False, "reason": f"monthly_limit reached ({used}/{monthly_limit})"}
    if rollback_used >= rollback_limit:
        return {"ok": False, "reason": f"rollback_limit reached ({rollback_used}/{rollback_limit})"}
    return {"ok": True, "reason": ""}


# ============================================================
# 工具 1: read_skill_config
# ============================================================
@mcp.tool()
def read_skill_config(skill_id: str) -> dict:
    """读取指定 Skill 的 evolve.yaml 配置

    Args:
        skill_id: 业务 Skill 的 ID（例如 auto_ppt_builder）

    Returns:
        dict: 完整的 evolve.yaml 内容；若不存在返回错误信息
    """
    path = _evolve_yaml(skill_id)
    if not path.exists():
        return {
            "error": f"evolve.yaml not found for skill '{skill_id}' at {path}",
            "hint": "该 Skill 可能尚未接入自进化系统。请先创建 evolve.yaml 文件。"
        }
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return {"error": f"YAML parse failed: {e}"}

    # Schema 校验
    schema = _load_schema("skill_config.json")
    if schema:
        try:
            validate(config, schema)
        except ValidationError as e:
            return {"error": f"schema validation failed: {e.message}", "config": config}

    return {"skill_id": skill_id, "config": config, "path": str(path)}


# ============================================================
# 工具 2: read_monitor_log
# ============================================================
@mcp.tool()
def read_monitor_log(skill_id: str, last_n: int = 10) -> dict:
    """读取指定 Skill 最近的监控日志

    Args:
        skill_id: 业务 Skill 的 ID
        last_n: 读取最近 N 条记录，默认 10

    Returns:
        dict: 包含 records 列表与统计信息
    """
    path = _monitor_log(skill_id)
    records = _read_last_n_jsonl(path, last_n)

    # Schema 校验（仅对最近一条做完整校验）
    schema = _load_schema("run_record.json")
    if schema and records:
        try:
            validate(records[-1], schema)
        except ValidationError as e:
            return {
                "error": f"latest record schema validation failed: {e.message}",
                "records": records,
                "stats": _compute_stats(records)
            }

    return {
        "skill_id": skill_id,
        "count": len(records),
        "records": records,
        "stats": _compute_stats(records)
    }


def _compute_stats(records: list[dict]) -> dict:
    """从日志中聚合统计"""
    if not records:
        return {"empty": True}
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
        "max_duration_ms": max(durations) if durations else 0
    }


# ============================================================
# 工具 3: propose_evolution
# ============================================================
@mcp.tool()
def propose_evolution(
    skill_id: str,
    diagnosis: str,
    target_point_id: str,
    operation: dict,
    evidence_log_ids: list[str],
    counterfactual: str,
    confidence: float
) -> dict:
    """提交一个 Skill 进化提案

    PoC stub 行为：
    - confidence < 0.6 → 入待审队列，不执行
    - confidence >= 0.6 → 校验白名单 + 预算，**仅打印操作**（不实际写文件，等阶段 3 实现 atom_ops）
    - 所有提案均写入审计日志

    Args:
        skill_id: 业务 Skill ID
        diagnosis: 根因诊断（1-2 句话）
        target_point_id: 目标点位 ID（如 "p1"）
        operation: 操作原语 {"pointer": "...", "op": "SET", "value": ...}
        evidence_log_ids: 证据日志 ID 列表
        counterfactual: 反事实结论
        confidence: 0.0-1.0 的置信度

    Returns:
        dict: 包含 status 和详情
    """
    # 1. 加载配置
    config_result = read_skill_config(skill_id)
    if "error" in config_result:
        return {"status": "failed", "error": config_result["error"]}
    config = config_result["config"]

    # 2. 白名单校验
    pointer = operation.get("pointer", "")
    ev_points = config.get("meta", {}).get("evolvable_points", [])
    if not any(p.get("pointer") == pointer for p in ev_points):
        _write_audit({
            "time": _now_iso(),
            "skill_id": skill_id,
            "iter_id": _gen_iter_id(),
            "action": "evolve",
            "op": f"REJECTED {operation.get('op')} {pointer}",
            "evidence_log_ids": evidence_log_ids,
            "result": "failure",
            "error_code": "B01"
        })
        return {
            "status": "failed",
            "error": f"pointer '{pointer}' not in evolvable_points whitelist",
            "whitelist": [p.get("pointer") for p in ev_points]
        }

    # 3. 置信度门限
    proposal = {
        "skill_id": skill_id,
        "diagnosis": diagnosis,
        "target_point_id": target_point_id,
        "operation": operation,
        "evidence_log_ids": evidence_log_ids,
        "counterfactual": counterfactual,
        "confidence": confidence,
        "submitted_at": _now_iso(),
        "status": "pending"
    }

    if confidence < 0.6:
        proposal["status"] = "queued_for_human_review"
        _enqueue_review(proposal)
        _write_audit({
            "time": _now_iso(),
            "skill_id": skill_id,
            "iter_id": _gen_iter_id(),
            "action": "evolve",
            "op": f"QUEUED {operation.get('op')} {pointer}",
            "evidence_log_ids": evidence_log_ids,
            "result": "success",
            "error_code": None
        })
        return {
            "status": "queued_for_human_review",
            "reason": f"confidence {confidence} < 0.6",
            "queue_path": str(USER_REVIEW_QUEUE),
            "proposal": proposal
        }

    # 4. 预算校验
    budget_check = _check_budget(skill_id, config)
    if not budget_check["ok"]:
        return {"status": "failed", "error": budget_check["reason"]}

    # 5. PoC stub：仅打印 + 审计，**不实际修改文件**
    _write_audit({
        "time": _now_iso(),
        "skill_id": skill_id,
        "iter_id": _gen_iter_id(),
        "action": "evolve",
        "op": f"STUB {operation.get('op')} {pointer} = {operation.get('value')}",
        "evidence_log_ids": evidence_log_ids,
        "result": "success",
        "error_code": None
    })

    return {
        "status": "stub_executed",
        "warning": "PoC 阶段 2 stub：未实际修改 evolve.yaml；阶段 3 将集成 atom_ops",
        "operation": operation,
        "proposal": proposal
    }


def _enqueue_review(proposal: dict) -> None:
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    with USER_REVIEW_QUEUE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(proposal, ensure_ascii=False) + "\n")


# ============================================================
# 工具 4: run_regression
# ============================================================
@mcp.tool()
def run_regression(skill_id: str) -> dict:
    """对指定 Skill 跑回归测试

    PoC stub：仅加载 test_cases.json，**不执行实际 Skill**。
    阶段 3 将集成 pytest runner。

    Args:
        skill_id: 业务 Skill ID

    Returns:
        dict: 包含用例数量与 stub 结果
    """
    cases_path = _skill_dir(skill_id) / "test_cases.json"
    if not cases_path.exists():
        return {
            "skill_id": skill_id,
            "warning": "test_cases.json not found",
            "hint": "请先创建回归用例文件"
        }
    try:
        cases = json.loads(cases_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {"error": f"test_cases.json parse failed: {e}"}

    # Schema 校验
    schema = _load_schema("test_case.json")
    if schema:
        for i, case in enumerate(cases if isinstance(cases, list) else [cases]):
            try:
                validate(case, schema)
            except ValidationError as e:
                return {"error": f"case[{i}] schema invalid: {e.message}"}

    case_list = cases if isinstance(cases, list) else [cases]
    return {
        "skill_id": skill_id,
        "warning": "PoC 阶段 2 stub：未实际执行用例",
        "case_count": len(case_list),
        "cases_loaded": [c.get("case_id") for c in case_list],
        "next_step": "阶段 3 将集成 pytest runner 实现真实执行"
    }


# ============================================================
# 工具 5: search_similar_skills
# ============================================================
@mcp.tool()
def search_similar_skills(skill_id: str, top_k: int = 3) -> dict:
    """向量检索与指定 Skill 相似的其他 Skill

    PoC stub：返回提示信息，阶段 3 将集成 FAISS。

    Args:
        skill_id: 业务 Skill ID
        top_k: 返回 Top K 个结果

    Returns:
        dict: 提示需要先构建向量索引
    """
    vector_index_path = RESOURCES_DIR / "vector.index"
    skill_ids_path = RESOURCES_DIR / "skill_ids.json"

    if not vector_index_path.exists() or not skill_ids_path.exists():
        return {
            "skill_id": skill_id,
            "warning": "向量索引未构建",
            "hint": "运行 python -m skill_evolver.vector_index --build 构建索引",
            "expected_path": str(vector_index_path),
            "top_k": top_k
        }

    # 阶段 3 将实际调用 FAISS
    return {
        "skill_id": skill_id,
        "warning": "PoC 阶段 2 stub：向量检索逻辑待阶段 3 实现",
        "top_k": top_k
    }


# ============================================================
# 资源：暴露 schema 给 MCP client
# ============================================================
@mcp.resource("schema://run_record")
def get_run_record_schema() -> str:
    """run_record.json schema 内容"""
    return json.dumps(_load_schema("run_record.json"), ensure_ascii=False, indent=2)


@mcp.resource("schema://skill_config")
def get_skill_config_schema() -> str:
    """skill_config.json schema 内容"""
    return json.dumps(_load_schema("skill_config.json"), ensure_ascii=False, indent=2)


@mcp.resource("schema://strategy")
def get_strategy_schema() -> str:
    """strategy.json schema 内容"""
    return json.dumps(_load_schema("strategy.json"), ensure_ascii=False, indent=2)


@mcp.resource("schema://test_case")
def get_test_case_schema() -> str:
    """test_case.json schema 内容"""
    return json.dumps(_load_schema("test_case.json"), ensure_ascii=False, indent=2)


@mcp.resource("schema://audit_log")
def get_audit_log_schema() -> str:
    """audit_log.json schema 内容"""
    return json.dumps(_load_schema("audit_log.json"), ensure_ascii=False, indent=2)


@mcp.resource("schema://workflow")
def get_workflow_schema() -> str:
    """workflow.json schema 内容"""
    return json.dumps(_load_schema("workflow.json"), ensure_ascii=False, indent=2)


# ============================================================
# 入口
# ============================================================
if __name__ == "__main__":
    print(f"[skill-evolver] HOME={HOME}", file=sys.stderr)
    print(f"[skill-evolver] SKILL_ROOT={SKILL_ROOT}", file=sys.stderr)
    print(f"[skill-evolver] EVO_HOME={EVO_HOME}", file=sys.stderr)
    print(f"[skill-evolver] SCHEMA_DIR exists={SCHEMA_DIR.exists()}", file=sys.stderr)
    print(f"[skill-evolver] Starting MCP server...", file=sys.stderr)
    mcp.run()