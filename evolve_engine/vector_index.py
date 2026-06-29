"""
vector_index.py - FAISS 向量索引构建与查询

基于 BAAI/bge-small-zh-v1.5（512 维）中文 embedding 模型。
旧版本曾使用 sentence-transformers/all-MiniLM-L6-v2（384 维，英文），
对中文相似度只有 0.2-0.5，无法满足跨 Skill 吸收质量，因此换为 BGE 中文模型。

BGE 中文模型相似度区间说明：
- 完全不相关：< 0.40
- 弱相关：    0.40 - 0.60
- 中等相关：  0.60 - 0.75
- 强相关：    0.75 - 0.90
- 高度相关：  > 0.90

可通过环境变量 SKILL_EVOLVER_EMBED_MODEL 切换模型，例如：
    set SKILL_EVOLVER_EMBED_MODEL=sentence-transformers/all-MiniLM-L6-v2
切换后 EMBED_DIM 也需要同步修改（MiniLM=384, bge-small-zh=512, bge-base-zh=768）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import yaml

try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    print("[ERROR] sentence-transformers required.", file=sys.stderr)
    sys.exit(1)

try:
    import faiss
except ImportError:
    print("[ERROR] faiss-cpu required.", file=sys.stderr)
    sys.exit(1)


# ============================================================
# 路径常量
# ============================================================
HOME = Path.home()
SKILL_ROOT = HOME / ".claude" / "skills"
EVO_HOME = SKILL_ROOT / "skill-evolver"
RESOURCES_DIR = EVO_HOME / "resources"
INDEX_PATH = RESOURCES_DIR / "vector.index"
SKILL_IDS_PATH = RESOURCES_DIR / "skill_ids.json"

# 模型注册表：model_name -> embed_dim
# 切换模型时只需更新 _MODEL_REGISTRY 即可
_MODEL_REGISTRY = {
    "BAAI/bge-small-zh-v1.5": 512,
    "BAAI/bge-base-zh-v1.5": 768,
    "sentence-transformers/all-MiniLM-L6-v2": 384,
}

# 允许通过环境变量切换模型，默认使用中文 BGE 模型
DEFAULT_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_NAME = os.environ.get("SKILL_EVOLVER_EMBED_MODEL", DEFAULT_MODEL_NAME)
EMBED_DIM = _MODEL_REGISTRY.get(MODEL_NAME, 512)

# 默认检索阈值
# BGE 中文模型 cosine 相似度通常在 0.5 - 0.95 区间
# - 0.65 起步：能召回中等以上相关 Skill
# - 若召回过少可下调至 0.55；若召回过多噪声大可上调至 0.75
# 英文 MiniLM 时代用 0.20 已不适用（中文模型分数天然更高）
DEFAULT_THRESHOLD = 0.65


# ============================================================
# 文本提取
# ============================================================
def _extract_skill_text(skill_id: str) -> str:
    """从 evolve.yaml 提取可索引的文本

    包含：
    - evolvable_section.runtime_params 中的字符串值（用作 Skill 用途线索）
    - evolvable_section.extend_prompts 中所有 enabled=true 的 prompt content
    """
    cfg_path = SKILL_ROOT / skill_id / "evolve.yaml"
    if not cfg_path.exists():
        return ""

    try:
        config = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return ""

    parts = [f"Skill: {skill_id}"]

    # 包含 extend_prompts 作为 Skill 能力描述
    extend_prompts = config.get("evolvable_section", {}).get("extend_prompts", [])
    for ep in extend_prompts:
        if ep.get("enabled", True):
            parts.append(ep.get("content", ""))

    return " | ".join(p for p in parts if p)


# ============================================================
# 模型（懒加载）
# ============================================================
_model = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        # Windows 上指定 cache_dir 避免权限问题
        # 优先使用 %USERPROFILE%\.cache\huggingface，权限可控
        cache_dir = os.environ.get(
            "HF_HOME",
            str(HOME / ".cache" / "huggingface"),
        )
        # 如果用户设置了 HF_ENDPOINT（如 https://hf-mirror.com），
        # sentence-transformers 内部会自动从该 endpoint 下载
        try:
            _model = SentenceTransformer(MODEL_NAME, cache_folder=cache_dir)
        except Exception as e:
            # 下载失败时给出明确的回退建议
            print(
                f"[ERROR] Failed to load model '{MODEL_NAME}': {e}\n"
                f"  Hint 1: check network / HF_ENDPOINT (try https://hf-mirror.com)\n"
                f"  Hint 2: fallback by setting SKILL_EVOLVER_EMBED_MODEL=\n"
                f"          sentence-transformers/all-MiniLM-L6-v2\n"
                f"  Hint 3: pre-download model files to {cache_dir}",
                file=sys.stderr,
            )
            raise
    return _model


# ============================================================
# 索引构建
# ============================================================
def build_index(skill_ids: list[str] | None = None) -> dict:
    """构建向量索引

    Args:
        skill_ids: 要索引的 Skill ID 列表；None 则扫描 SKILL_ROOT 下所有有 evolve.yaml 的目录

    Returns:
        {"count": N, "index_path": "...", "skill_ids": [...]}
    """
    if skill_ids is None:
        skill_ids = []
        for d in SKILL_ROOT.iterdir():
            if d.is_dir() and (d / "evolve.yaml").exists() and d.name != "skill-evolver":
                skill_ids.append(d.name)
        skill_ids.sort()

    if not skill_ids:
        return {"count": 0, "error": "no skills with evolve.yaml found"}

    # 提取文本 + 编码
    model = _get_model()
    texts = [_extract_skill_text(sid) for sid in skill_ids]
    embeddings = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)

    # 构建 FAISS 索引（内积 = cosine 因为已归一化）
    index = faiss.IndexFlatIP(EMBED_DIM)
    index.add(embeddings.astype("float32"))

    # 保存
    RESOURCES_DIR.mkdir(parents=True, exist_ok=True)
    faiss.write_index(index, str(INDEX_PATH))
    SKILL_IDS_PATH.write_text(
        json.dumps(skill_ids, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "count": index.ntotal,
        "index_path": str(INDEX_PATH),
        "skill_ids": skill_ids,
    }


# ============================================================
# 索引加载与查询
# ============================================================
def _load_index():
    if not INDEX_PATH.exists() or not SKILL_IDS_PATH.exists():
        return None, None
    index = faiss.read_index(str(INDEX_PATH))
    skill_ids = json.loads(SKILL_IDS_PATH.read_text(encoding="utf-8"))
    return index, skill_ids


def search(query_skill_id: str, top_k: int = 5,
           threshold: float = DEFAULT_THRESHOLD) -> list[dict]:
    """检索与指定 Skill 相似的其他 Skill

    Args:
        query_skill_id: 查询 Skill ID
        top_k: 返回 Top K 个
        threshold: cosine 相似度阈值（低于此值丢弃）

    Returns:
        [{"skill_id": "...", "score": 0.87}, ...]
    """
    index, skill_ids = _load_index()
    if index is None:
        return []

    if query_skill_id not in skill_ids:
        # 临时嵌入查询文本
        query_text = _extract_skill_text(query_skill_id)
        if not query_text:
            return []
        query_emb = _get_model().encode([query_text], normalize_embeddings=True)
    else:
        idx = skill_ids.index(query_skill_id)
        query_emb = np.zeros((1, EMBED_DIM), dtype="float32")
        query_emb[0] = index.reconstruct(int(idx))

    # 检索 top_k + 1（可能包含自身）
    k = min(top_k + 1, index.ntotal)
    scores, indices = index.search(query_emb.astype("float32"), k)

    results = []
    for score, idx in zip(scores[0], indices[0]):
        if idx < 0 or idx >= len(skill_ids):
            continue
        sid = skill_ids[int(idx)]
        if sid == query_skill_id:
            continue  # 排除自身
        if score < threshold:
            continue
        results.append({"skill_id": sid, "score": round(float(score), 4)})

    return results[:top_k]


if __name__ == "__main__":
    # 自检：构建 + 检索
    print("Building index...")
    result = build_index()
    print(json.dumps(result, ensure_ascii=False, indent=2))

    if result["count"] > 1:
        print("\nTesting search...")
        for sid in result["skill_ids"]:
            hits = search(sid, top_k=3)
            print(f"\n  {sid}:")
            for h in hits:
                print(f"    -> {h['skill_id']} (score={h['score']})")