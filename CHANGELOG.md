# Changelog

所有重要变更记录在此。

## [0.1.0] - 2026-06-29

### PoC 阶段完成

#### 核心模块
- 监控埋点 `monitor.py`：自动 PII 脱敏、record_id 全局唯一
- 快速通道 `quick_fix.py`：规则匹配零 LLM 决策
- 原子操作 `atom_ops.py`：白名单 + Git 快照 + 预算校验 + ruamel.yaml 保留注释
- 向量索引 `vector_index.py`：BGE 中文 embedding（512 维） + FAISS IndexFlatIP + 0.65 阈值
- 跨 Skill 吸收 `absorption.py`：error_code 匹配 + 冲突解决 + 人工 review 队列
- 治理模块：
  - `pii.py` — 字段名匹配 + email 替换
  - `budget.py` — 月度预算 + 自动重置
  - `audit.py` — 不可篡改审计
  - `strategy_gc.py` — 归档（不删除）+ revive

#### MCP Server
- 5 个工具：`read_skill_config` / `read_monitor_log` / `propose_evolution` / `run_regression` / `search_similar_skills`
- 6 个 schema resources
- stdio transport

#### 测试
- 6 个测试文件 / 32+ 用例
- `test_stub_smoke.py` / `test_record_id_unique.py` / `test_f1_inject.py` / `test_absorption.py` / `test_governance.py` / `test_mcp_integration.py`
- 全部通过

#### 文档
- 改进落地版 v4.0（设计）
- PoC 实施总结
- 部署与运维手册

### 已知问题
- Windows `.git` 文件锁偶发问题
- BGE 模型首次下载需 HF_ENDPOINT 镜像或离线包
- 业务 Skill 需手动注册
