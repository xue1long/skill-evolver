"""
absorption.py - 跨技能经验吸收

流程（v4.0 方案第 6.2 节）：
  Step 1: 错误码匹配 → 候选池
  Step 2: 向量检索 → 候选池补充
  Step 3: 提取候选 Skill 的 extend_prompts（enabled=true + source=manual）
  Step 4: 冲突消解
          - 已有 prompt 语义重复 → 跳过
          - 已有 prompt 语义冲突 → 标记 alternative=true
  Step 5: 写入 user_review_queue.jsonl（不直接 APPEND）

绝对禁止：未经过人工 review 就直接修改 evolve.yaml。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path.home() / ".claude" / "skills" / "skill-evolver"))
from evolve_engine.vector_index import search, _extract_skill_text, _get_model  # noqa: E402


HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"
USER_REVIEW_QUEUE = RESOURCES_DIR / "user_review_queue.jsonl"

# 语义相似度阈值（用于判断"重复"或"冲突"）
DUPLICATE_THRESHOLD = 0.80
CONFLICT_THRESHOLD = 0.50  # 高度相似但非重复 → 视为冲突


# ============================================================
# 辅助
# ============================================================
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _gen_proposal_id() -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = str(datetime.now().microsecond // 1000)[-4:].zfill(4)
    return f"absorb_{ts}_{suffix}"


def _load_skill_config(skill_id: str) -> dict:
    p = SKILL_ROOT / skill_id / "evolve.yaml"
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def _get_skill_extend_prompts(skill_id: str, source_filter: str | None = "manual") -> list[dict]:
    """获取 Skill 的 extend_prompts（默认仅 manual 源）"""
    config = _load_skill_config(skill_id)
    prompts = config.get("evolvable_section", {}).get("extend_prompts", [])
    if source_filter:
        prompts = [p for p in prompts if p.get("source") == source_filter]
    return [p for p in prompts if p.get("enabled", True)]


# ============================================================
# Step 1+2: 错误码匹配 + 向量检索
# ============================================================
def _candidate_skills_by_error(target_skill_id: str, error_code: str | None = None) -> list[str]:
    """根据错误码 + 向量相似度返回候选 Skill 列表"""
    candidates = set()

    # Step 1: 错误码匹配（扫描所有 Skill 的 monitor_log）
    if error_code:
        for d in SKILL_ROOT.iterdir():
            if not d.is_dir() or d.name == "skill-evolver" or d.name == target_skill_id:
                continue
            log_path = d / "monitor_log.jsonl"
            if not log_path.exists():
                continue
            for line in log_path.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                    if rec.get("error_code") == error_code:
                        candidates.add(d.name)
                        break
                except json.JSONDecodeError:
                    continue

    # Step 2: 向量检索补充
    try:
        hits = search(target_skill_id, top_k=5, threshold=0.20)
        for h in hits:
            candidates.add(h["skill_id"])
    except Exception:
        pass

    return [c for c in candidates if c != target_skill_id]


# ============================================================
# Step 3: 提取候选 prompts
# ============================================================
def _extract_candidate_prompts(source_skill_id: str) -> list[dict]:
    """提取源 Skill 中可被吸收的 prompts（带 source_skill_id 标记）"""
    prompts = _get_skill_extend_prompts(source_skill_id, source_filter="manual")
    return [
        {
            **p,
            "source_skill_id": source_skill_id,
            "absorbed_at": _now_iso(),
        }
        for p in prompts
    ]


# ============================================================
# Step 4: 冲突消解
# ============================================================
def _resolve_conflicts(target_skill_id: str, candidates: list[dict]) -> list[dict]:
    """
    对每个候选 prompt：
    - 与目标已有 prompt 高度相似（> DUPLICATE_THRESHOLD）→ 丢弃
    - 与目标已有 prompt 中度相似（> CONFLICT_THRESHOLD）→ 标记 alternative=true
    - 否则 → 加入候选
    """
    existing = _get_skill_extend_prompts(target_skill_id, source_filter=None)
    if not existing:
        return candidates

    existing_texts = [e.get("content", "") for e in existing]
    existing_emb = _get_model().encode(existing_texts, normalize_embeddings=True)

    resolved = []
    for c in candidates:
        cand_text = c.get("content", "")
        if not cand_text:
            continue
        cand_emb = _get_model().encode([cand_text], normalize_embeddings=True)
        sims = (existing_emb @ cand_emb.T).flatten()
        max_sim = float(sims.max()) if len(sims) else 0.0

        if max_sim >= DUPLICATE_THRESHOLD:
            # 重复，跳过
            continue
        if max_sim >= CONFLICT_THRESHOLD:
            # 冲突，标记备选
            c = {**c, "alternative": True, "conflict_similarity": round(max_sim, 3)}
        resolved.append(c)

    return resolved


# ============================================================
# Step 5: 写入候选队列
# ============================================================
def _enqueue_review(proposal: dict) -> None:
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    with USER_REVIEW_QUEUE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(proposal, ensure_ascii=False) + "\n")


# ============================================================
# 主入口
# ============================================================
def propose_absorption(
    target_skill_id: str,
    error_code: str | None = None,
    diagnosis: str = "",
    evidence_log_ids: list[str] | None = None,
) -> dict:
    """生成一个跨技能吸收提案（不直接修改任何 Skill）

    Args:
        target_skill_id: 需要改进的 Skill ID
        error_code: 触发的错误码（可选）
        diagnosis: 问题描述
        evidence_log_ids: 证据日志 ID

    Returns:
        {
            "proposal_id": "absorb_xxx",
            "target_skill_id": "...",
            "candidate_prompts": [...],   # 已消解冲突
            "needs_human_review": True,
        }
    """
    # Step 1+2: 找候选 Skill
    candidates = _candidate_skills_by_error(target_skill_id, error_code)

    # Step 3: 提取候选 prompts
    all_candidates = []
    for src in candidates:
        all_candidates.extend(_extract_candidate_prompts(src))

    # Step 4: 冲突消解
    resolved = _resolve_conflicts(target_skill_id, all_candidates)

    proposal = {
        "proposal_id": _gen_proposal_id(),
        "submitted_at": _now_iso(),
        "target_skill_id": target_skill_id,
        "trigger_error_code": error_code,
        "diagnosis": diagnosis,
        "evidence_log_ids": evidence_log_ids or [],
        "candidate_source_skills": candidates,
        "candidate_prompts": resolved,
        "needs_human_review": True,
        "status": "pending",
    }

    # Step 5: 入队（不修改任何 Skill）
    _enqueue_review(proposal)

    return proposal


def approve_proposal(proposal_id: str, accept_indices: list[int] | None = None) -> dict:
    """人工审批：接受指定索引的候选 prompts（通过 atom_ops APPEND 到目标 Skill）

    Args:
        proposal_id: 提案 ID
        accept_indices: 接受的候选索引；None 表示全部接受；空列表表示拒绝

    Returns:
        {"status": "applied|rejected", "applied_count": N, "applied_prompts": [...]}
    """
    if not USER_REVIEW_QUEUE.exists():
        return {"status": "failed", "error": "no queue file"}

    lines = USER_REVIEW_QUEUE.read_text(encoding="utf-8").splitlines()
    target_line = None
    target_idx = -1
    for i, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("proposal_id") == proposal_id:
            target_line = rec
            target_idx = i
            break

    if target_line is None:
        return {"status": "failed", "error": f"proposal_id not found: {proposal_id}"}

    candidates = target_line.get("candidate_prompts", [])

    if accept_indices is None:
        accept_indices = list(range(len(candidates)))
    else:
        accept_indices = [i for i in accept_indices if 0 <= i < len(candidates)]

    if not accept_indices:
        # 全部拒绝：从队列删除，标记 rejected
        target_line["status"] = "rejected"
        target_line["decided_at"] = _now_iso()
        lines[target_idx] = json.dumps(target_line, ensure_ascii=False)
        USER_REVIEW_QUEUE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"status": "rejected", "applied_count": 0}

    # 通过 atom_ops APPEND 到目标 Skill
    from evolve_engine.atom_ops import execute_op, AtomicOpsError

    target_skill_id = target_line["target_skill_id"]
    applied = []
    for i in accept_indices:
        cand = candidates[i]
        # 重写为吸收格式（保留 source=absorbed 标记）
        prompt_obj = {
            "prompt_id": f"absorbed_{cand.get('source_skill_id', 'unknown')}_{i}",
            "content": cand["content"],
            "source": "absorbed",
            "source_skill_id": cand.get("source_skill_id"),
            "absorbed_at": _now_iso(),
            "evidence_log_ids": target_line.get("evidence_log_ids", []),
            "enabled": cand.get("alternative", False),  # 默认禁用（alternative），人工启用
        }
        try:
            result = execute_op(
                skill_id=target_skill_id,
                op={
                    "pointer": "/evolvable_section/extend_prompts",
                    "op": "APPEND",
                    "value": prompt_obj,
                },
                evidence_log_ids=target_line.get("evidence_log_ids", []),
                counterfactual=f"Apply absorbed prompt from {cand.get('source_skill_id')}",
                risk_level="medium",
            )
            applied.append({"index": i, "prompt_id": prompt_obj["prompt_id"], "result": result})
        except AtomicOpsError as e:
            applied.append({"index": i, "error": str(e)})

    # 更新提案状态
    target_line["status"] = "applied"
    target_line["decided_at"] = _now_iso()
    target_line["applied"] = applied
    lines[target_idx] = json.dumps(target_line, ensure_ascii=False)
    USER_REVIEW_QUEUE.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {
        "status": "applied",
        "applied_count": len([a for a in applied if "result" in a]),
        "applied_prompts": applied,
    }


if __name__ == "__main__":
    # 自检
    print("=== absorption self-test ===")
    target = "auto_ppt_builder"
    print(f"\n--- Propose absorption for {target} ---")
    proposal = propose_absorption(
        target_skill_id=target,
        error_code="T01",
        diagnosis="timeout 频繁，需要借鉴同类 Skill 的优化经验",
        evidence_log_ids=["rec_20260629154627_fdd15d"],
    )
    print(json.dumps(proposal, ensure_ascii=False, indent=2))