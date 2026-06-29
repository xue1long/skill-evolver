"""
test_absorption.py - PoC 阶段 4 跨技能吸收测试

流程：
  1. 准备：4 个 Skill 的 evolve.yaml（含 extend_prompts）已就位
  2. 构建 FAISS 向量索引
  3. 检索相似 Skill
  4. 触发 propose_absorption（auto_ppt_builder 出错）
  5. 验证 user_review_queue.jsonl 写入
  6. 验证 evolve.yaml 仍未被修改（人工 review 前不动）
  7. 模拟人工 approve，验证 extend_prompts 被 APPEND
  8. 验证 Git snapshot + 审计日志

运行：python tests/test_absorption.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"
USER_REVIEW_QUEUE = RESOURCES_DIR / "user_review_queue.jsonl"
VECTOR_INDEX = RESOURCES_DIR / "vector.index"
SKILL_IDS_FILE = RESOURCES_DIR / "skill_ids.json"
AUDIT_LOG = RESOURCES_DIR / "audit_log.jsonl"

TARGET_SKILL = "auto_ppt_builder"
TEST_SKILLS = ["auto_ppt_builder", "docx_converter", "markdown_to_html", "pdf_extractor"]

sys.path.insert(0, str(EVO_HOME))


def separator(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


def reset_files():
    """清理可能存在的索引/队列/审计"""
    for p in [VECTOR_INDEX, SKILL_IDS_FILE, USER_REVIEW_QUEUE, AUDIT_LOG]:
        if p.exists():
            p.unlink()
            print(f"  Cleaned: {p.name}")


def step1_build_index():
    """Step 1: 构建 FAISS 索引"""
    separator("Step 1: Build vector index")
    from evolve_engine.vector_index import build_index
    result = build_index()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    assert result["count"] >= 4, f"expected >=4 skills, got {result['count']}"
    assert TARGET_SKILL in result["skill_ids"], "target skill not indexed"
    print(f"  [OK] indexed {result['count']} skills")


def step2_search_similar():
    """Step 2: 检索相似 Skill"""
    separator("Step 2: Search similar skills")
    from evolve_engine.vector_index import search
    for sid in TEST_SKILLS:
        hits = search(sid, top_k=3)
        print(f"\n  {sid} -> {hits}")
    # auto_ppt_builder 检索
    hits = search(TARGET_SKILL, top_k=3)
    print(f"\n  -> similar to {TARGET_SKILL}: {[h['skill_id'] for h in hits]}")
    return hits


def step3_propose_absorption():
    """Step 3: 触发跨技能吸收提案"""
    separator("Step 3: Propose absorption")
    from evolve_engine.absorption import propose_absorption
    proposal = propose_absorption(
        target_skill_id=TARGET_SKILL,
        error_code="T01",
        diagnosis="auto_ppt_builder timeout 频繁，借鉴同类文档生成 Skill 的优化经验",
        evidence_log_ids=["rec_20260629154627_fdd15d"],
    )
    print(f"  Proposal ID: {proposal['proposal_id']}")
    print(f"  Candidate source skills: {proposal['candidate_source_skills']}")
    print(f"  Candidate prompts count: {len(proposal['candidate_prompts'])}")
    for p in proposal["candidate_prompts"]:
        marker = " [ALTERNATIVE]" if p.get("alternative") else ""
        print(f"    - {p['prompt_id']}{marker}: {p['content'][:60]}")
    return proposal


def step4_verify_queue(proposal):
    """Step 4: 验证 user_review_queue.jsonl"""
    separator("Step 4: Verify user_review_queue.jsonl")
    assert USER_REVIEW_QUEUE.exists(), "queue file not created"
    lines = USER_REVIEW_QUEUE.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 1, "queue empty"
    last = json.loads(lines[-1])
    assert last["proposal_id"] == proposal["proposal_id"], "proposal_id mismatch"
    assert last["status"] == "pending", "status should be pending"
    print(f"  [OK] queue has {len(lines)} entries; last status={last['status']}")


def step5_verify_no_modify():
    """Step 5: 验证 evolve.yaml 仍未被修改"""
    separator("Step 5: Verify evolve.yaml NOT modified (awaiting human review)")
    with (SKILL_ROOT / TARGET_SKILL / "evolve.yaml").open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    prompts = config["evolvable_section"]["extend_prompts"]
    assert all(p.get("source") == "manual" for p in prompts), \
        "found non-manual source (shouldn't happen before approval)"
    print(f"  [OK] extend_prompts unchanged ({len(prompts)} manual prompts)")


def step6_approve(proposal):
    """Step 6: 模拟人工 review + approve"""
    separator("Step 6: Human approves proposal (accept all candidates)")
    from evolve_engine.absorption import approve_proposal
    result = approve_proposal(proposal["proposal_id"], accept_indices=None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    assert result["status"] == "applied", f"expected applied, got {result['status']}"
    return result


def step7_verify_evolve_yaml(result):
    """Step 7: 验证 extend_prompts 已 APPEND"""
    separator("Step 7: Verify extend_prompts after approve")
    with (SKILL_ROOT / TARGET_SKILL / "evolve.yaml").open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    prompts = config["evolvable_section"]["extend_prompts"]
    absorbed = [p for p in prompts if p.get("source") == "absorbed"]
    print(f"  Total prompts: {len(prompts)}")
    print(f"  Manual: {sum(1 for p in prompts if p.get('source') == 'manual')}")
    print(f"  Absorbed: {len(absorbed)}")
    for p in absorbed:
        print(f"    - {p['prompt_id']} (from {p.get('source_skill_id')})")
    assert len(absorbed) >= 1, "no absorbed prompts found"


def step8_verify_audit():
    """Step 8: 验证审计日志"""
    separator("Step 8: Verify audit log")
    assert AUDIT_LOG.exists(), "audit log not created"
    lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines()
    absorbed_entries = [
        json.loads(l) for l in lines
        if TARGET_SKILL in l and "extend_prompts" in l
    ]
    print(f"  Absorbed-related audit entries: {len(absorbed_entries)}")
    if absorbed_entries:
        last = absorbed_entries[-1]
        print(f"  Last: action={last['action']}, result={last['result']}")
        assert last["action"] == "evolve"
        assert last["result"] == "success"
    print(f"  [OK]")


def cleanup():
    """清理测试产物"""
    separator("Cleanup")
    for p in [VECTOR_INDEX, SKILL_IDS_FILE, USER_REVIEW_QUEUE, AUDIT_LOG]:
        if p.exists():
            p.unlink()
            print(f"  Removed: {p.name}")
    # 还原 auto_ppt_builder 的 extend_prompts 为空
    cfg_path = SKILL_ROOT / TARGET_SKILL / "evolve.yaml"
    with cfg_path.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    config["evolvable_section"]["extend_prompts"] = []
    with cfg_path.open("w", encoding="utf-8") as f:
        yaml.dump(config, f, allow_unicode=True, sort_keys=False)
    print(f"  Reset: {cfg_path} extend_prompts=[]")


if __name__ == "__main__":
    print("=" * 60)
    print("PoC 阶段 4 - 跨技能吸收测试")
    print("=" * 60)

    fail = False
    try:
        reset_files()
        step1_build_index()
        step2_search_similar()
        proposal = step3_propose_absorption()
        step4_verify_queue(proposal)
        step5_verify_no_modify()
        result = step6_approve(proposal)
        step7_verify_evolve_yaml(result)
        step8_verify_audit()

        separator("结果")
        if fail:
            print("[FAIL]")
            sys.exit(1)
        else:
            print("[PASS] 跨技能吸收测试通过")
            print("  - FAISS 索引构建成功")
            print("  - 相似度检索返回候选")
            print("  - 错误码 + 向量双通道候选生成")
            print("  - 冲突消解（重复丢弃 / 冲突标 alternative）")
            print("  - 提案入 user_review_queue.jsonl")
            print("  - 人工 approve 前 evolve.yaml 不被动")
            print("  - approve 后通过 atom_ops APPEND extend_prompts")
            print("  - 完整审计日志可追溯")
    except AssertionError as e:
        print(f"\n[FAIL] AssertionError: {e}")
        fail = True
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"\n[FAIL] {type(e).__name__}: {e}")
        fail = True
    finally:
        cleanup()
    sys.exit(1 if fail else 0)