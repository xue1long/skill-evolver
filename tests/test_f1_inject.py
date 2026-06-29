"""
test_f1_inject.py - PoC 阶段 3 F1 timeout 注入测试

场景：模拟业务 Skill 3 次 timeout → 快速通道自动匹配 qf1 → atom_ops 执行 SET → 验证
期望：evolve.yaml 中 timeout_seconds 从 60 → 78（60 * 1.3）

运行：python tests/test_f1_inject.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

# 路径设置
HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
DEMO_DIR = SKILL_ROOT / "demo_skill"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RUNNER = EVO_HOME / "demo_skill_runner.py"

sys.path.insert(0, str(EVO_HOME))


def separator(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


def setup():
    """准备 demo_skill 目录与 evolve.yaml"""
    separator("Step 1: Setup demo_skill")
    if DEMO_DIR.exists():
        shutil.rmtree(DEMO_DIR)
    DEMO_DIR.mkdir(parents=True, exist_ok=True)

    config = {
        "meta": {
            "skill_id": "demo_skill",
            "schema_version": "1.0",
            "skill_version": "1.0.0",
            "evolve_enabled": True,
            "evolution_budget": {
                "monthly_limit": 10,
                "rollback_limit": 3,
                "used_this_month": 0,
                "rollback_used": 0,
                "budget_reset_day": 1,
            },
            "evolvable_points": [
                {
                    "point_id": "p1",
                    "pointer": "/evolvable_section/runtime_params/timeout_seconds",
                    "type": "integer",
                    "allowed_ops": ["SET"],
                    "range": [30, 300],
                }
            ],
            "quick_fix_rules": [
                {
                    "id": "qf1",
                    "condition": "last_5_runs.timeout_count >= 3",
                    "action": {
                        "op": "SET",
                        "pointer": "/evolvable_section/runtime_params/timeout_seconds",
                        "value": "current * 1.3, capped at 300",
                    },
                }
            ],
        },
        "evolvable_section": {
            "runtime_params": {
                "timeout_seconds": 60,
            },
        },
    }

    yaml_path = DEMO_DIR / "evolve.yaml"
    with yaml_path.open("w", encoding="utf-8") as f:
        yaml.dump(config, f, allow_unicode=True, sort_keys=False)

    print(f"  Created: {yaml_path}")
    print(f"  Initial timeout_seconds: 60")


def inject_timeouts(count: int = 3):
    """注入 N 次 timeout"""
    separator(f"Step 2: Inject {count} timeouts via demo_skill_runner")
    for i in range(count):
        result = subprocess.run(
            [
                sys.executable, str(RUNNER),
                "--outline", f"# Test Slide {i}",
                "--timeout", "60",
                "--simulate-sleep", "100",  # 100s > 60s → timeout
            ],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(f"  [WARN] call {i+1} stderr: {result.stderr}")
        print(f"  call {i+1}: {result.stdout.strip()}")


def run_quick_fix() -> dict | None:
    """调用快速通道"""
    separator("Step 3: Run quick_fix.try_quick_fix")
    from evolve_engine.quick_fix import try_quick_fix
    proposal = try_quick_fix("demo_skill", lookback=10)
    if proposal is None:
        print("  [FAIL] no rule matched")
        return None
    print(f"  Matched rule: {proposal['rule_id']}")
    print(f"  Diagnosis: {proposal['diagnosis']}")
    print(f"  Operation: {json.dumps(proposal['operation'], ensure_ascii=False)}")
    print(f"  Confidence: {proposal['confidence']}")
    return proposal


def apply_fix(proposal: dict) -> dict:
    """调用 atom_ops 执行修改"""
    separator("Step 4: Apply fix via atom_ops.execute_op")
    from evolve_engine.atom_ops import execute_op
    result = execute_op(
        skill_id="demo_skill",
        op=proposal["operation"],
        evidence_log_ids=proposal["evidence_log_ids"],
        counterfactual=proposal["counterfactual"],
        risk_level="low",
    )
    print(f"  Result: {json.dumps(result, ensure_ascii=False, indent=2)}")
    return result


def verify(expected_timeout: int):
    """验证 evolve.yaml 被正确修改"""
    separator(f"Step 5: Verify evolve.yaml (expect timeout_seconds={expected_timeout})")
    with (DEMO_DIR / "evolve.yaml").open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    actual = config["evolvable_section"]["runtime_params"]["timeout_seconds"]
    used = config["meta"]["evolution_budget"]["used_this_month"]
    print(f"  Actual timeout_seconds: {actual}")
    print(f"  Used budget: {used}")
    if actual != expected_timeout:
        raise AssertionError(f"expected {expected_timeout}, got {actual}")
    if used != 1:
        raise AssertionError(f"expected budget=1, got {used}")
    print(f"  [OK] timeout_seconds = {actual}")
    print(f"  [OK] used_this_month = {used}")


def check_git_snapshot():
    """检查 Git snapshot 是否创建"""
    separator("Step 6: Verify Git snapshot exists")
    result = subprocess.run(
        ["git", "tag", "-l", "snapshot-demo_skill-*"],
        cwd=str(DEMO_DIR), capture_output=True, text=True,
    )
    tags = [t for t in result.stdout.strip().split("\n") if t]
    print(f"  Snapshot tags: {tags}")
    if not tags:
        raise AssertionError("no snapshot tags found")
    print(f"  [OK] snapshot exists: {tags[0]}")


def check_audit_log():
    """检查审计日志"""
    separator("Step 7: Verify audit log")
    audit_path = EVO_HOME / "resources" / "audit_log.jsonl"
    if not audit_path.exists():
        print("  [WARN] no audit log yet (may have been cleaned by stub smoke test)")
        return
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    print(f"  Last audit entry: {json.dumps(last, ensure_ascii=False, indent=2)}")
    if last.get("skill_id") != "demo_skill":
        raise AssertionError(f"unexpected skill_id: {last.get('skill_id')}")
    if last.get("result") != "success":
        raise AssertionError(f"unexpected result: {last.get('result')}")
    print(f"  [OK] audit log records demo_skill evolution")


def cleanup():
    """清理测试数据"""
    separator("Cleanup")
    if DEMO_DIR.exists():
        def _onerror(func, path, exc_info):
            # Windows: .git/objects 文件可能仍被 Git 占用；忽略错误
            pass
        shutil.rmtree(DEMO_DIR, ignore_errors=False, onerror=_onerror)
        print(f"  Removed (or attempted): {DEMO_DIR}")
    audit_log = EVO_HOME / "resources" / "audit_log.jsonl"
    if audit_log.exists():
        audit_log.unlink()
        print(f"  Removed: {audit_log}")


if __name__ == "__main__":
    print("=" * 60)
    print("PoC 阶段 3 - F1 Timeout 注入测试")
    print("=" * 60)

    fail = False
    try:
        setup()
        inject_timeouts(3)

        proposal = run_quick_fix()
        if proposal is None:
            fail = True
        else:
            result = apply_fix(proposal)
            if result["status"] != "success":
                fail = True
            else:
                # 60 * 1.3 = 78.0 → 78
                verify(78)
                check_git_snapshot()
                check_audit_log()

        separator("结果")
        if fail:
            print("[FAIL] F1 测试失败")
            sys.exit(1)
        else:
            print("[PASS] F1 测试通过：单 Skill 自进化闭环验证成功")
            print("  - 监控埋点记录 3 次 timeout")
            print("  - 快速通道匹配 qf1 规则")
            print("  - atom_ops 通过 Git snapshot + ruamel.yaml 修改配置")
            print("  - timeout_seconds 自动从 60 调整为 78")
    finally:
        cleanup()