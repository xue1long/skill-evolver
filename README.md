# skill-evolver

> 自进化 Skill 引擎 — 让 Claude Code 业务 Skill 在运行中自我优化

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-compatible-green.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

## 这是什么

`skill-evolver` 是一个**元 Skill**（Meta-Skill），通过 MCP 协议接入 Claude Code，让任何业务 Skill 具备以下能力：

| 能力 | 描述 |
|------|------|
| **运行监控** | 记录每次 Skill 调用的状态、耗时、错误码（自动 PII 脱敏） |
| **快速自愈** | 命中预设规则时自动调参（无需 LLM 决策） |
| **跨 Skill 吸收** | 一个 Skill 的成功经验可被其他相似 Skill 借鉴 |
| **原子操作 + Git 快照** | 所有配置变更都自动备份，可一键回滚 |
| **预算治理** | 每月演化次数 / 回滚次数有上限，避免失控 |

## 快速开始

### 1. 安装依赖

```bash
git clone https://github.com/xue1long/skill-evolver.git
cd skill-evolver
pip install -r requirements.txt
```

### 2. 接入 Claude Code

编辑 `~/.claude/.mcp.json`：

```json
{
  "mcpServers": {
    "skill-evolver": {
      "command": "python",
      "args": ["mcp_server.py"],
      "cwd": "C:\\Users\\HP\\.claude\\skills\\skill-evolver"
    }
  }
}
```

重启 Claude Code 后会自动加载 5 个工具。

### 3. 让业务 Skill 接入自进化

业务 Skill 目录下创建 `evolve.yaml`：

```yaml
meta:
  skill_id: my_business_skill
  schema_version: "1.0"
  evolve_enabled: true
  evolution_budget:
    monthly_limit: 10
    rollback_limit: 3
    used_this_month: 0
    rollback_used: 0
  evolvable_points:
    - point_id: p1
      pointer: "/evolvable_section/runtime_params/timeout_seconds"
      type: "integer"
      allowed_ops: ["SET"]
      range: [30, 300]
    - point_id: p2
      pointer: "/evolvable_section/runtime_params/max_retry"
      type: "integer"
      allowed_ops: ["SET"]
      range: [1, 10]
  quick_fix_rules:
    - id: qf1
      condition: "last_5_runs.timeout_count >= 3"
      action:
        op: "SET"
        pointer: "/evolvable_section/runtime_params/timeout_seconds"
        value: "current * 1.3, capped at 300"
evolvable_section:
  runtime_params:
    timeout_seconds: 60
    max_retry: 3
```

### 4. 业务代码里调用埋点

```python
from skill_evolver.evolve_engine.monitor import log_run

# 业务执行完成后
log_run(
    skill_id="my_business_skill",
    status="success",  # success / failure / timeout / exception
    duration_ms=1234,
)
```

### 5. 跑测试

```bash
cd tests
python test_stub_smoke.py
python test_record_id_unique.py
python test_f1_inject.py
python test_absorption.py
python test_governance.py
python test_mcp_integration.py
```

## 5 个 MCP 工具

| 工具 | 作用 |
|------|------|
| `read_skill_config(skill_id)` | 读取 `evolve.yaml` 当前状态 |
| `read_monitor_log(skill_id, last_n)` | 读取最近 N 条监控记录 + 聚合统计 |
| `propose_evolution(skill_id, diagnosis, target_point_id, operation, evidence_log_ids, counterfactual, confidence)` | 提交一次演化提案（自动校验白名单 + 预算 + Git 快照） |
| `run_regression(skill_id)` | 跑回归用例（用 test_cases.json） |
| `search_similar_skills(skill_id, top_k)` | 跨 Skill 搜索相似经验（BGE 中文 embedding + FAISS） |

## 架构

```
业务 Skill (mcp_client)
    ↓ log_run()
    ↓
monitor.py → monitor_log.jsonl (PII 脱敏)
    ↓
quick_fix.py → 规则匹配 → atom_ops.execute_op
    ↓                              ↓
    ↓                    Git snapshot + 白名单 + 预算校验
    ↓                              ↓
    ↓                    evolve.yaml (原子修改 + ruamel.yaml 保留注释)
    ↓
audit_log.jsonl ← atom_ops
    ↓
    └── 治理：budget.py / audit.py / pii.py / strategy_gc.py
```

## 6 个 JSON Schema

`evolve_engine/schemas/` 下：
- `run_record.json` — 监控记录
- `skill_config.json` — 业务 Skill 配置
- `strategy.json` — 演化策略
- `test_case.json` — 回归用例
- `audit_log.json` — 审计日志
- `workflow.json` — 工作流

## 安全模型

- ✅ **白名单**：只能修改 `evolvable_points` 内声明的 JSON Pointer
- ✅ **Git 快照**：每次修改前自动 commit + tag，回滚用 `git reset --hard <tag>`
- ✅ **预算上限**：`monthly_limit` / `rollback_limit` 超限拒绝
- ✅ **PII 脱敏**：`api_key` / `password` / `email` 写入前自动替换
- ✅ **审计日志**：所有操作不可篡改地写入 `audit_log.jsonl`
- ✅ **cross-skill 吸收**：需人工 review 队列，不自动写入

## 已知限制

- 中文 embedding 阈值 0.65（BGE 模型），跨 Skill 相似度匹配需人工调参
- Windows 上 `.git` 文件锁偶发问题，建议用 `WSL` 或避免并发修改
- 业务 Skill 需手动注册（无自动发现机制）

## 路线图

- [ ] 中文 embedding 模型可插拔（`SKILL_EVOLVER_EMBED_MODEL`）
- [ ] 业务 Skill 自动发现（扫描 `~/.claude/skills/`）
- [ ] Web UI for 审计/审批
- [ ] 多用户协作（per-user budget）

## 许可

MIT — 详见 [LICENSE](LICENSE)

## 相关

- 设计文档：`docs/2026-06-29 自进化 Skill 系统 —— 改进落地版 v4.0.md`
- 实施总结：`docs/2026-06-29 自进化 Skill 系统 —— PoC 实施总结.md`
- 部署手册：`docs/2026-06-29 自进化 Skill 系统 —— 部署与运维手册.md`
