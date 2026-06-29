"""
test_record_id_unique.py - 回归测试：_gen_record_id 同秒内唯一性

运行：python tests/test_record_id_unique.py
"""
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

EVO_HOME = Path.home() / ".claude" / "skills" / "skill-evolver"
sys.path.insert(0, str(EVO_HOME))

fail_count = 0

spec = importlib.util.spec_from_file_location("monitor", EVO_HOME / "evolve_engine" / "monitor.py")
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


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
# Test 1: 同秒连续调用 100 次，全部唯一
# ============================================================
separator("Test 1: 100 consecutive calls in same second, all unique")
ids = []
t0 = time.time()
for _ in range(100):
    ids.append(monitor._gen_record_id())
elapsed = time.time() - t0
print(f"  [INFO] generated 100 ids in {elapsed:.4f}s")
unique_count = len(set(ids))
assert_eq(unique_count, 100, "100 unique record_ids")


# ============================================================
# Test 2: 格式校验 (正则 ^rec_[0-9]{14}_[a-f0-9]{6}$)
# ============================================================
separator("Test 2: format validation")
pattern = re.compile(r"^rec_[0-9]{14}_[a-f0-9]{6}$")
all_match = all(pattern.match(rid) for rid in ids)
assert_true(all_match, f"all 100 ids match ^rec_[0-9]{{14}}_[a-f0-9]{{6}}$")
if not all_match:
    for rid in ids:
        if not pattern.match(rid):
            print(f"  [DEBUG] malformed: {rid}")


# ============================================================
# Test 3: 微秒碰撞模拟 - 手工伪造微秒相同的情况
# ============================================================
separator("Test 3: simulate microsecond collision (counter fallback)")
# 临时 mock datetime.now 让它返回固定微秒，强制同微秒场景
from datetime import datetime as _dt

class _FrozenDateTime:
    """返回固定微秒的 datetime 替代品。"""
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _dt(2026, 6, 29, 15, 46, 28, 123456)
        return _dt(2026, 6, 29, 15, 46, 28, 123456, tzinfo=tz)

    @classmethod
    def fromisoformat(cls, s):
        return _dt.fromisoformat(s)


# monkey-patch datetime 模块引用
import datetime as _dtmod
real_datetime = _dtmod.datetime
_dtmod.datetime = _FrozenDateTime

# 重新调用 100 次，此时微秒都是 123456
collision_ids = []
for _ in range(100):
    collision_ids.append(monitor._gen_record_id())

# 恢复
_dtmod.datetime = real_datetime

unique_collision = len(set(collision_ids))
assert_eq(unique_collision, 100, "100 unique ids even with frozen microsecond (counter fallback)")
# 同时验证格式
all_match_collision = all(pattern.match(rid) for rid in collision_ids)
assert_true(all_match_collision, "all collision-test ids match format")


# ============================================================
# Test 4: 真实流程集成 - log_run() 写 10 条记录
# ============================================================
separator("Test 4: integration test - log_run() writes 10 unique records")
test_skill_id = "__record_id_test__"
test_log_path = monitor._monitor_log_path(test_skill_id)

# 清理可能残留
test_log_path.unlink(missing_ok=True)

logged_ids = []
for i in range(10):
    rid = monitor.log_run(
        skill_id=test_skill_id,
        status="success",
        duration_ms=10 + i,
        input_data={"idx": i, "api_key": "should_redact"},
    )
    logged_ids.append(rid)

# 读取文件验证
assert_true(test_log_path.exists(), f"log file created at {test_log_path}")
lines = test_log_path.read_text(encoding="utf-8").splitlines()
assert_eq(len(lines), 10, "10 lines written to jsonl")

records = [json.loads(line) for line in lines]
file_ids = [r["record_id"] for r in records]
assert_eq(len(set(file_ids)), 10, "10 unique record_ids in file")
# 同时确认 in-memory 和 file 一致
assert_eq(set(logged_ids), set(file_ids), "in-memory ids match file ids")

# schema 关键字段存在
assert_true("record_id" in records[0], "record has record_id field")
assert_true("timestamp" in records[0], "record has timestamp field")
assert_eq(records[0]["skill_id"], test_skill_id, "skill_id persisted")
assert_eq(records[0]["status"], "success", "status persisted")

# 验证 PII 脱敏仍生效（monitor.log_run 内部调用 _sanitize）
assert_true("input_hash" in records[0], "input_hash computed (sanitization path still works)")


# ============================================================
# Test 5: 高并发压力（1000 次）
# ============================================================
separator("Test 5: stress test - 1000 calls")
stress_ids = set()
for _ in range(1000):
    stress_ids.add(monitor._gen_record_id())
assert_eq(len(stress_ids), 1000, "1000 unique ids under stress")


# ============================================================
# Cleanup
# ============================================================
separator("Cleanup")
test_log_path.unlink(missing_ok=True)
print(f"  Removed: {test_log_path}")


print("\n" + "="*60)
if fail_count == 0:
    print("ALL TESTS PASSED")
else:
    print(f"FAILED: {fail_count} assertions")
print("="*60)
sys.exit(0 if fail_count == 0 else 1)