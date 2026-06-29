"""
test_governance.py - "治理与运维"阶段冒烟测试

覆盖 4 个新模块：strategy_gc / pii / budget / audit。
使用临时副本，不污染真实业务数据。

运行：python tests/test_governance.py
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

EVO_HOME = Path.home() / ".claude" / "skills" / "skill-evolver"
sys.path.insert(0, str(EVO_HOME))


# ============================================================
# 通用工具
# ============================================================
fail_count = 0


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


def assert_ge(actual, threshold, label):
    global fail_count
    status = "OK" if actual >= threshold else "FAIL"
    if status == "FAIL":
        fail_count += 1
    print(f"  [{status}] {label}: actual={actual!r} >= {threshold!r}")
    return status == "OK"


def assert_le(actual, threshold, label):
    global fail_count
    status = "OK" if actual <= threshold else "FAIL"
    if status == "FAIL":
        fail_count += 1
    print(f"  [{status}] {label}: actual={actual!r} <= {threshold!r}")
    return status == "OK"


def separator(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


# ============================================================
# 加载新模块（动态 import，避免 pii.py 名称冲突）
# ============================================================
def _load(mod_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pii = _load("pii", EVO_HOME / "evolve_engine" / "pii.py")
budget = _load("budget", EVO_HOME / "evolve_engine" / "budget.py")
strategy_gc = _load("strategy_gc", EVO_HOME / "evolve_engine" / "strategy_gc.py")
audit = _load("audit", EVO_HOME / "evolve_engine" / "audit.py")


# ============================================================
# 临时环境：重定向到 tmp 目录，避免污染真实 RESOURCES_DIR
# ============================================================
TMP_DIR = Path(tempfile.mkdtemp(prefix="evo_governance_test_"))
TMP_RESOURCES = TMP_DIR / "resources"
TMP_RESOURCES.mkdir(parents=True, exist_ok=True)
TMP_ARCHIVE = TMP_RESOURCES / "archive"
TMP_SKILLS = TMP_DIR / "skills"
TMP_SKILLS.mkdir(parents=True, exist_ok=True)

# Monkey-patch 路径常量
strategy_gc.RESOURCES_DIR = TMP_RESOURCES
strategy_gc.ARCHIVE_DIR = TMP_ARCHIVE
strategy_gc.POOL_PATH = TMP_RESOURCES / "strategy_pool.json"
audit.RESOURCES_DIR = TMP_RESOURCES
audit.AUDIT_LOG = TMP_RESOURCES / "audit_log.jsonl"
budget.SKILL_ROOT = TMP_SKILLS
budget.RESOURCES_DIR = TMP_RESOURCES


# ============================================================
# Test 1: pii.sanitize
# ============================================================
separator("Test 1: pii.sanitize")

assert_eq(
    pii.sanitize({"api_key": "sk-abc123", "user": "alice"}),
    {"api_key": "[REDACTED]", "user": "alice"},
    "top-level api_key redacted",
)
assert_eq(
    pii.sanitize({"nested": {"password": "p@ss", "ok": 1}}),
    {"nested": {"password": "[REDACTED]", "ok": 1}},
    "nested password redacted",
)
assert_eq(
    pii.sanitize({"contact": "user@example.com"}),
    {"contact": "[EMAIL]"},
    "email redacted",
)
assert_eq(
    pii.sanitize([{"token": "tk_xyz", "name": "bob"}]),
    [{"token": "[REDACTED]", "name": "bob"}],
    "list of dict with token",
)
assert_eq(
    pii.redact_string("Authorization: Bearer abcdef.token_xyz"),
    "Authorization: Bearer [REDACTED]",
    "Bearer token redacted in string",
)
assert_true(pii.is_sensitive_key("API_KEY"), "is_sensitive_key API_KEY")
assert_true(pii.is_sensitive_key("mySecret"), "is_sensitive_key mySecret")
assert_true(not pii.is_sensitive_key("username"), "username not sensitive")
assert_eq(
    pii.redact_email("mail me at a@b.com or c@d.org"),
    "mail me at [EMAIL] or [EMAIL]",
    "redact_email multiple",
)


# ============================================================
# Test 2: strategy_gc.run_gc — 空池子不报错
# ============================================================
separator("Test 2: strategy_gc.run_gc empty pool")

# 删除任何遗留
if strategy_gc.POOL_PATH.exists():
    strategy_gc.POOL_PATH.unlink()
result = strategy_gc.run_gc()
assert_eq(result.get("scanned"), 0, "empty pool scanned=0")
assert_eq(result.get("archived"), 0, "empty pool archived=0")
assert_eq(result.get("reason"), "empty_pool", "reason=empty_pool")
assert_true(not strategy_gc.POOL_PATH.exists(), "no file written for empty pool")


# ============================================================
# Test 3: strategy_gc.run_gc — 归档写入文件 + 主池 archived=true
# ============================================================
separator("Test 3: strategy_gc.run_gc archives old low-evidence strategies")

# 构造策略池：3 条
# - s_old: 200 天前用过，evidence=0 → 应归档
# - s_recent: 30 天前用过 → 不应归档
# - s_no_evidence_but_old: 200 天前用过，evidence=5 → 不应归档（>= MIN_EVIDENCE）
now = datetime.now(timezone.utc)
old_ts = (now - timedelta(days=200)).isoformat()
recent_ts = (now - timedelta(days=30)).isoformat()

pool_in = [
    {
        "strategy_id": "s_old",
        "category": "param_tuning",
        "rule": "old low evidence",
        "applies_to": [],
        "evidence_count": 0,
        "success_count": 0,
        "create_time": old_ts,
        "last_used": old_ts,
    },
    {
        "strategy_id": "s_recent",
        "category": "prompt_pattern",
        "rule": "recently used",
        "applies_to": [],
        "evidence_count": 0,
        "success_count": 0,
        "create_time": recent_ts,
        "last_used": recent_ts,
    },
    {
        "strategy_id": "s_strong",
        "category": "error_handling",
        "rule": "old but well-evidenced",
        "applies_to": [],
        "evidence_count": 5,
        "success_count": 3,
        "create_time": old_ts,
        "last_used": old_ts,
    },
]
strategy_gc.POOL_PATH.write_text(
    json.dumps(pool_in, ensure_ascii=False, indent=2),
    encoding="utf-8",
)

result = strategy_gc.run_gc()
assert_eq(result.get("scanned"), 3, "scanned=3")
assert_eq(result.get("archived"), 1, "archived=1 (s_old)")
assert_eq(result.get("skipped"), 2, "skipped=2 (s_recent + s_strong)")

# 主池仍有 3 条，s_old 已 archived=true
pool_after = json.loads(strategy_gc.POOL_PATH.read_text(encoding="utf-8"))
assert_eq(len(pool_after), 3, "pool still has 3 entries")
by_id = {s["strategy_id"]: s for s in pool_after}
assert_eq(by_id["s_old"].get("archived"), True, "s_old.archived=true in main pool")
assert_true("unused" in by_id["s_old"].get("archive_reason", ""), "s_old.archive_reason set")
assert_eq(by_id["s_recent"].get("archived", False), False, "s_recent not archived")
assert_eq(by_id["s_strong"].get("archived", False), False, "s_strong not archived")

# 归档文件已生成
expected_archive = TMP_ARCHIVE / f"archived_{now.strftime('%Y%m%d')}.json"
assert_true(expected_archive.exists(), f"archive file exists: {expected_archive.name}")
archive_data = json.loads(expected_archive.read_text(encoding="utf-8"))
assert_eq(len(archive_data), 1, "archive file has 1 entry")
assert_eq(archive_data[0]["strategy_id"], "s_old", "archived strategy_id=s_old")


# ============================================================
# Test 4: strategy_gc.revive
# ============================================================
separator("Test 4: strategy_gc.revive restores archived strategy")

# 先把 s_recent 归档，便于测 revive：手动把 last_used 改到 200 天前
pool_after[1]["last_used"] = (now - timedelta(days=200)).isoformat()
strategy_gc.POOL_PATH.write_text(
    json.dumps(pool_after, ensure_ascii=False, indent=2),
    encoding="utf-8",
)
# 同时重置归档文件
expected_archive.write_text("[]", encoding="utf-8")

result2 = strategy_gc.run_gc()
assert_ge(result2.get("archived", 0), 1, "second GC archives >=1")

# 此时 s_recent 已在主池中 archived=true
pool_after2 = json.loads(strategy_gc.POOL_PATH.read_text(encoding="utf-8"))
arc_files = list(TMP_ARCHIVE.glob("archived_*.json"))
assert_true(len(arc_files) >= 1, ">=1 archive files")

# 找到包含 s_recent 的归档文件
target_archive = None
for f in arc_files:
    data = json.loads(f.read_text(encoding="utf-8"))
    if any(e.get("strategy_id") == "s_recent" for e in data):
        target_archive = f
        break
assert_true(target_archive is not None, "found archive containing s_recent")

# revive
ok = strategy_gc.revive(target_archive.name, "s_recent")
assert_true(ok, "revive returned True")

# 主池中 s_recent 应 archived=false，无 archive_reason
pool_after3 = json.loads(strategy_gc.POOL_PATH.read_text(encoding="utf-8"))
by_id3 = {s["strategy_id"]: s for s in pool_after3}
assert_eq(by_id3["s_recent"].get("archived"), False, "s_recent.archived=false after revive")
assert_true("archive_reason" not in by_id3["s_recent"], "s_recent.archive_reason removed")


# ============================================================
# Test 5: budget.check_budget
# ============================================================
separator("Test 5: budget.check_budget — three branches")

# Skill A：充足
skill_a = TMP_SKILLS / "skill_a"
skill_a.mkdir(parents=True, exist_ok=True)
(skill_a / "evolve.yaml").write_text(
    """meta:
  evolution_budget:
    monthly_limit: 10
    used_this_month: 2
    rollback_limit: 5
    rollback_used_this_month: 0
""",
    encoding="utf-8",
)
res_a = budget.check_budget("skill_a")
assert_true(res_a["ok"] is True, "skill_a: ok=True (充足)")
assert_eq(res_a["remaining"], 8, "skill_a: remaining=8")

# Skill B：月度超限
skill_b = TMP_SKILLS / "skill_b"
skill_b.mkdir(parents=True, exist_ok=True)
(skill_b / "evolve.yaml").write_text(
    """meta:
  evolution_budget:
    monthly_limit: 5
    used_this_month: 5
    rollback_limit: 5
    rollback_used_this_month: 0
""",
    encoding="utf-8",
)
res_b = budget.check_budget("skill_b")
assert_true(res_b["ok"] is False, "skill_b: ok=False (月度超限)")
assert_true("monthly_limit" in res_b["reason"], "skill_b: reason mentions monthly_limit")

# Skill C：回滚超限
skill_c = TMP_SKILLS / "skill_c"
skill_c.mkdir(parents=True, exist_ok=True)
(skill_c / "evolve.yaml").write_text(
    """meta:
  evolution_budget:
    monthly_limit: 10
    used_this_month: 1
    rollback_limit: 3
    rollback_used_this_month: 3
""",
    encoding="utf-8",
)
res_c = budget.check_budget("skill_c")
assert_true(res_c["ok"] is False, "skill_c: ok=False (回滚超限)")
assert_true("rollback_limit" in res_c["reason"], "skill_c: reason mentions rollback_limit")


# ============================================================
# Test 6: budget.inc_used
# ============================================================
separator("Test 6: budget.inc_used increments counter")

before = budget.check_budget("skill_a")
budget.inc_used("skill_a", kind="evolve")
after = budget.check_budget("skill_a")
assert_eq(after["monthly_used"], before["monthly_used"] + 1, "evolve: monthly_used +1")

budget.inc_used("skill_a", kind="rollback")
after2 = budget.check_budget("skill_a")
assert_eq(after2["rollback_used"], after["rollback_used"] + 1, "rollback: rollback_used +1")

# 未知 kind 抛错
threw = False
try:
    budget.inc_used("skill_a", kind="bogus")
except ValueError:
    threw = True
assert_true(threw, "inc_used rejects invalid kind")


# ============================================================
# Test 7: budget.summary
# ============================================================
separator("Test 7: budget.summary aggregates all skills")
summary = budget.summary()
assert_true("skill_a" in summary, "summary has skill_a")
assert_true("skill_b" in summary, "summary has skill_b")
assert_true("skill_c" in summary, "summary has skill_c")
assert_eq(summary["skill_a"]["monthly_used"], 3, "summary skill_a monthly_used=3 (start=2 + 1 inc)")


# ============================================================
# Test 8: budget.reset_monthly_if_due
# ============================================================
separator("Test 8: budget.reset_monthly_if_due")

# 设置 skill_d：上个月的时间戳 + budget_reset_day=1
skill_d = TMP_SKILLS / "skill_d"
skill_d.mkdir(parents=True, exist_ok=True)
last_month = (now.replace(day=1) - timedelta(days=1))
(skill_d / "evolve.yaml").write_text(
    f"""meta:
  evolution_budget:
    monthly_limit: 10
    used_this_month: 7
    rollback_limit: 5
    rollback_used_this_month: 2
    budget_reset_day: 1
    last_reset_at: {last_month.isoformat()}
""",
    encoding="utf-8",
)
reset_done = budget.reset_monthly_if_due("skill_d")
assert_true(reset_done, "reset executed (new month)")
after_reset = budget.check_budget("skill_d")
assert_eq(after_reset["monthly_used"], 0, "monthly_used=0 after reset")
assert_eq(after_reset["rollback_used"], 0, "rollback_used=0 after reset")

# 再次调用应不触发
reset_again = budget.reset_monthly_if_due("skill_d")
assert_true(not reset_again, "second reset returns False")


# ============================================================
# Test 9: audit.query
# ============================================================
separator("Test 9: audit.query — filter by skill_id and action")

# 写入测试审计日志
audit_entries = [
    {"time": "2026-06-29T10:00:00+00:00", "skill_id": "skill_a", "iter_id": "iter_20260629100000_0001",
     "action": "evolve", "op": "SET /x = 1", "result": "success"},
    {"time": "2026-06-29T10:01:00+00:00", "skill_id": "skill_a", "iter_id": "iter_20260629100100_0001",
     "action": "evolve", "op": "SET /x = 2", "result": "failure", "error_code": "D01"},
    {"time": "2026-06-29T10:02:00+00:00", "skill_id": "skill_b", "iter_id": "iter_20260629100200_0001",
     "action": "rollback", "op": "ROLLBACK", "result": "success"},
    {"time": "2026-06-29T10:03:00+00:00", "skill_id": "skill_a", "iter_id": "iter_20260629100300_0001",
     "action": "rollback", "op": "ROLLBACK", "result": "rolled_back"},
    {"time": "2026-06-29T10:04:00+00:00", "skill_id": "skill_b", "iter_id": "iter_20260629100400_0001",
     "action": "evolve", "op": "SET /y = 5", "result": "success"},
]
audit.AUDIT_LOG.write_text(
    "\n".join(json.dumps(e) for e in audit_entries) + "\n",
    encoding="utf-8",
)

all_skill_a = audit.query(skill_id="skill_a", limit=100)
assert_eq(len(all_skill_a), 3, "query skill_a -> 3 entries")
only_evolve = audit.query(skill_id="skill_a", action="evolve", limit=100)
assert_eq(len(only_evolve), 2, "query skill_a + action=evolve -> 2")
only_rollback_b = audit.query(skill_id="skill_b", action="rollback", limit=100)
assert_eq(len(only_rollback_b), 1, "query skill_b + action=rollback -> 1")
since_filter = audit.query(since="2026-06-29T10:02:00+00:00", limit=100)
assert_eq(len(since_filter), 3, "query since=10:02 -> 3 entries (10:02/03/04)")

# limit 限制
limited = audit.query(limit=2)
assert_eq(len(limited), 2, "limit=2 -> 2 entries")

# 空 skill
empty = audit.query(skill_id="nonexistent_xyz")
assert_eq(len(empty), 0, "no matches -> empty list")


# ============================================================
# Test 10: audit.last_n & count_by_action
# ============================================================
separator("Test 10: audit.last_n & count_by_action")

last3 = audit.last_n(3)
assert_eq(len(last3), 3, "last_n(3) -> 3 entries")
assert_eq(last3[-1]["skill_id"], "skill_b", "last entry is skill_b at 10:04")

last2_a = audit.last_n(2, skill_id="skill_a")
assert_eq(len(last2_a), 2, "last_n(2, skill_a) -> 2 entries")
assert_eq(last2_a[0]["iter_id"], "iter_20260629100100_0001", "first is iter_...1001")
assert_eq(last2_a[1]["iter_id"], "iter_20260629100300_0001", "second is iter_...1003")

cnt = audit.count_by_action()
assert_eq(cnt.get("evolve"), 3, "count evolve=3")
assert_eq(cnt.get("rollback"), 2, "count rollback=2")

cnt_a = audit.count_by_action(skill_id="skill_a")
assert_eq(cnt_a.get("evolve"), 2, "skill_a evolve=2")
assert_eq(cnt_a.get("rollback"), 1, "skill_a rollback=1")


# ============================================================
# Test 11: audit.success_rate
# ============================================================
separator("Test 11: audit.success_rate")

# skill_a: 3 entries -> 1 success, 1 failure, 1 rolled_back => 1/3
rate_a = audit.success_rate("skill_a")
assert_eq(rate_a, round(1 / 3, 3), "skill_a success_rate=0.333")

# skill_b: 2 entries -> 2 success => 1.0
rate_b = audit.success_rate("skill_b")
assert_eq(rate_b, 1.0, "skill_b success_rate=1.0")

# 空 skill
rate_empty = audit.success_rate("nonexistent_xyz")
assert_eq(rate_empty, 0.0, "unknown skill success_rate=0.0")


# ============================================================
# Test 12: audit.format_entry
# ============================================================
separator("Test 12: audit.format_entry")

formatted = audit.format_entry(audit_entries[0])
assert_true("evolve" in formatted, "formatted contains action=evolve")
assert_true("skill_a" in formatted, "formatted contains skill_a")
assert_true("iter_20260629100000_0001" in formatted, "formatted contains iter_id")
assert_true("success" in formatted, "formatted contains result=success")

formatted_err = audit.format_entry(audit_entries[1])
assert_true("D01" in formatted_err, "formatted contains error_code=D01")
assert_true("failure" in formatted_err, "formatted contains result=failure")


# ============================================================
# Test 13: list_archived
# ============================================================
separator("Test 13: strategy_gc.list_archived")
listed = strategy_gc.list_archived()
assert_true(len(listed) >= 1, f"list_archived returns >=1 entry (got {len(listed)})")
ids = {e["strategy_id"] for e in listed}
# test 4 reset the same-day archive file before re-archiving s_recent
assert_true("s_recent" in ids, "s_recent in archive list")
assert_true("archive_file" in listed[0], "entry has archive_file")


# ============================================================
# Cleanup
# ============================================================
separator("Cleanup")
try:
    shutil.rmtree(TMP_DIR, ignore_errors=True)
    print(f"  Removed tmp dir: {TMP_DIR}")
except Exception as e:
    print(f"  Cleanup warning: {e}")


# ============================================================
# Summary
# ============================================================
print("\n" + "="*60)
if fail_count == 0:
    print("ALL TESTS PASSED")
else:
    print(f"FAILED: {fail_count} assertions")
print("="*60)
sys.exit(0 if fail_count == 0 else 1)
