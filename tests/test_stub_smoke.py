"""
test_stub_smoke.py - PoC 阶段 2 stub 自检脚本

验证 mcp_server.py 的 5 个工具函数（绕过 MCP 协议层直接调用）逻辑正确。

运行：python tests/test_stub_smoke.py
"""
import json
import sys
import importlib.util
from pathlib import Path

# 动态导入 mcp_server 模块（绕过 mcp.run()）
EVO_HOME = Path.home() / ".claude" / "skills" / "skill-evolver"
sys.path.insert(0, str(EVO_HOME))

fail_count = 0

spec = importlib.util.spec_from_file_location("mcp_server", EVO_HOME / "mcp_server.py")
mcp_server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp_server)


def separator(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


def assert_eq(actual, expected, label):
    global fail_count
    status = "OK" if actual == expected else "FAIL"
    if status == "FAIL":
        fail_count += 1
    print(f"  [{status}] {label}: expected={expected!r}, actual={actual!r}")
    return actual == expected


def assert_true(condition, label):
    global fail_count
    status = "OK" if condition else "FAIL"
    if status == "FAIL":
        fail_count += 1
    print(f"  [{status}] {label}")
    return condition


# ============================================================
# Test 1: read_skill_config
# ============================================================
separator("Test 1: read_skill_config")
result = mcp_server.read_skill_config("auto_ppt_builder")
assert_true("error" not in result, "no error key")
assert_eq(result.get("skill_id"), "auto_ppt_builder", "skill_id match")
config = result.get("config", {})
assert_eq(config.get("meta", {}).get("skill_id"), "auto_ppt_builder", "config.meta.skill_id")
assert_true(len(config.get("meta", {}).get("evolvable_points", [])) == 3, "3 evolvable_points")
assert_eq(
    config.get("evolvable_section", {}).get("runtime_params", {}).get("max_retry"),
    3, "initial max_retry=3"
)

# 不存在的 Skill
err_result = mcp_server.read_skill_config("nonexistent_skill_xyz")
assert_true("error" in err_result, "nonexistent returns error")


# ============================================================
# Test 2: read_monitor_log
# ============================================================
separator("Test 2: read_monitor_log")
result = mcp_server.read_monitor_log("auto_ppt_builder", last_n=5)
assert_true("stats" in result, "has stats key")
assert_eq(result.get("count"), 0, "empty monitor_log returns 0 records")
assert_true(result["stats"].get("empty") is True, "stats.empty=True for empty log")

# 手动写入 5 条监控日志后再次测试
log_path = mcp_server._monitor_log("auto_ppt_builder")
log_path.parent.mkdir(parents=True, exist_ok=True)
sample_records = [
    {"record_id": f"rec_2026062912000{i}_abcdef{i}", "skill_id": "auto_ppt_builder",
     "timestamp": f"2026-06-29T12:00:0{i}+00:00", "status": "success", "duration_ms": 100 + i*10}
    for i in range(5)
]
sample_records.append({"record_id": "rec_20260629120006_a1b2c3", "skill_id": "auto_ppt_builder",
                      "timestamp": "2026-06-29T12:00:06+00:00", "status": "timeout", "duration_ms": 60000})
log_path.write_text("\n".join(json.dumps(r) for r in sample_records) + "\n", encoding="utf-8")

result = mcp_server.read_monitor_log("auto_ppt_builder", last_n=10)
assert_true(result["count"] == 6, f"6 records loaded (got {result['count']})")
stats = result["stats"]
assert_eq(stats["success"], 5, "5 success")
assert_eq(stats["timeout"], 1, "1 timeout")
assert_eq(stats["success_rate"], 0.833, "success_rate ≈ 0.833")


# ============================================================
# Test 3: propose_evolution（白名单内 + 高 confidence）
# ============================================================
separator("Test 3: propose_evolution (white-listed + high confidence)")
result = mcp_server.propose_evolution(
    skill_id="auto_ppt_builder",
    diagnosis="检测到 1 次 timeout，建议提升 timeout_seconds",
    target_point_id="p2",
    operation={
        "pointer": "/evolvable_section/runtime_params/timeout_seconds",
        "op": "SET",
        "value": 78
    },
    evidence_log_ids=["rec_20260629120006_a1b2c3"],
    counterfactual="如果不调整，下一次类似输入仍会 timeout",
    confidence=0.85
)
assert_true("warning" in result, "PoC stub warning present")
assert_true(result.get("status") == "stub_executed", f"status=stub_executed (got {result.get('status')})")
assert_eq(result.get("operation", {}).get("value"), 78, "operation.value=78")


# ============================================================
# Test 4: propose_evolution（白名单外 → 拒绝）
# ============================================================
separator("Test 4: propose_evolution (not in whitelist → reject)")
result = mcp_server.propose_evolution(
    skill_id="auto_ppt_builder",
    diagnosis="尝试修改冻结区",
    target_point_id="x1",
    operation={
        "pointer": "/meta/skill_version",
        "op": "SET",
        "value": "9.9.9"
    },
    evidence_log_ids=[],
    counterfactual="",
    confidence=0.99
)
assert_true(result.get("status") == "failed", "status=failed")
assert_true("B01" in result.get("error", "") or "whitelist" in result.get("error", ""), "error mentions whitelist/B01")


# ============================================================
# Test 5: propose_evolution（低 confidence → 入队人工）
# ============================================================
separator("Test 5: propose_evolution (low confidence → human review queue)")
result = mcp_server.propose_evolution(
    skill_id="auto_ppt_builder",
    diagnosis="不确定是否需要调整",
    target_point_id="p1",
    operation={
        "pointer": "/evolvable_section/runtime_params/max_retry",
        "op": "SET",
        "value": 5
    },
    evidence_log_ids=[],
    counterfactual="",
    confidence=0.4
)
assert_eq(result.get("status"), "queued_for_human_review", "status=queued_for_human_review")
queue_path = mcp_server.USER_REVIEW_QUEUE
assert_true(queue_path.exists(), f"queue file exists at {queue_path}")
queue_lines = queue_path.read_text(encoding="utf-8").splitlines()
assert_true(len(queue_lines) >= 1, f"queue has >=1 entries (got {len(queue_lines)})")


# ============================================================
# Test 6: run_regression（stub）
# ============================================================
separator("Test 6: run_regression")
result = mcp_server.run_regression("auto_ppt_builder")
assert_true(result.get("case_count") == 3, f"3 cases loaded (got {result.get('case_count')})")
assert_true("warning" in result, "stub warning present")
assert_eq(
    set(result.get("cases_loaded", [])),
    {"tc_normal_light", "tc_normal_dark", "tc_edge_no_slides"},
    "all 3 case_ids loaded"
)


# ============================================================
# Test 7: search_similar_skills（stub，索引不存在）
# ============================================================
separator("Test 7: search_similar_skills (no index)")
result = mcp_server.search_similar_skills("auto_ppt_builder", top_k=3)
assert_true("warning" in result, "warning present")
assert_true(result.get("top_k") == 3, "top_k=3")


# ============================================================
# Test 8: Audit log 累积检查
# ============================================================
separator("Test 8: Audit log accumulated entries")
audit_path = mcp_server.AUDIT_LOG
assert_true(audit_path.exists(), f"audit log exists at {audit_path}")
lines = audit_path.read_text(encoding="utf-8").splitlines()
print(f"  [INFO] audit log entries: {len(lines)}")
assert_true(len(lines) >= 3, f">=3 audit entries (got {len(lines)})")

# 验证最近一条的 schema
last_entry = json.loads(lines[-1])
assert_true("action" in last_entry, "last entry has action field")
assert_true("skill_id" in last_entry, "last entry has skill_id")
assert_true("iter_id" in last_entry, "last entry has iter_id")


# ============================================================
# Cleanup
# ============================================================
separator("Cleanup")
log_path.unlink(missing_ok=True)
print(f"  Removed: {log_path}")

audit_path.unlink(missing_ok=True)
print(f"  Removed: {audit_path}")

queue_path.unlink(missing_ok=True)
print(f"  Removed: {queue_path}")


print("\n" + "="*60)
if fail_count == 0:
    print("ALL TESTS PASSED")
else:
    print(f"FAILED: {fail_count} assertions")
print("="*60)
sys.exit(0 if fail_count == 0 else 1)