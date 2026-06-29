---
name: skill-evolver
description: 自进化 Skill 系统的 Meta-Skill 入口。当用户希望分析 Skill 失败日志、优化 Skill 参数、跨技能吸收经验、或理解某个业务 Skill 的运行状况时激活。
---

# skill-evolver

自进化 Skill 引擎。通过 MCP 工具 `read_skill_config` / `read_monitor_log` / `propose_evolution` / `run_regression` / `search_similar_skills` 操作系统。

## 何时使用

- 用户说"优化 X Skill"、"改进 X"、"让 X 更稳"、"为什么 X 经常失败"
- 用户要求跨 Skill 借鉴经验
- 用户要求评估某个 Skill 的成功率/运行状况
- 用户要求触发一次回归测试

## 何时不要使用

- 用户只是要用某个业务 Skill 完成具体任务（直接调用业务 Skill，不要经过本 Meta-Skill）
- 用户要修改 SKILL.md 内容（本引擎不修改 SKILL.md，告知用户需手动编辑）

## 工作流程

1. **诊断**：调用 `read_skill_config` + `read_monitor_log` 了解现状
2. **匹配快速通道**：先用规则判断能否直接修复（无需 LLM 决策）
3. **否则进入复杂通道**：分析根因，构造操作原语
4. **提交提案**：调用 `propose_evolution`，confidence < 0.6 转人工 review
5. **回归验证**：调用 `run_regression` 验证修改未破坏既有功能
6. **沉淀经验**：成功案例写入 `global_case.json`，策略写入 `strategy_pool.json`

## 安全约束（绝对不可违反）

1. **绝不修改 SKILL.md 内容**（除非用户显式指令"修改 SKILL.md"）
2. **只通过 evolvable_points 白名单内的 JSON Pointer 修改字段**
3. **所有操作前必须先调用 `read_skill_config` 加载当前状态**
4. **confidence < 0.6 时不要直接执行 `propose_evolution`，先向用户说明不确定性**
5. **每次修改后必须调用 `run_regression`**，失败立即建议回滚

## 输出格式（复杂通道）

构造操作原语时，**必须**输出 JSON：

```json
{
  "diagnosis": "1-2 句话说明根因",
  "target_point_id": "p1",
  "operation": {
    "pointer": "/evolvable_section/runtime_params/timeout_seconds",
    "op": "SET",
    "value": 78
  },
  "evidence_log_ids": ["rec_20260629_xxxxxx"],
  "counterfactual": "如果不做此修改，案例 X 的 timeout 问题会持续",
  "confidence": 0.75
}
```

## 调用示例

```
用户："为什么 auto_ppt_builder 经常 timeout？"

Step 1: read_skill_config("auto_ppt_builder")
Step 2: read_monitor_log("auto_ppt_builder", last_n=10)
Step 3: 分析（统计最近 10 条中 timeout_count）
Step 4: 若 timeout_count >= 3，走快速通道（直接调 propose_evolution SET timeout_seconds）
Step 5: 跑回归 run_regression("auto_ppt_builder")
```

## 错误处理

- `propose_evolution` 返回 `status: "queued_for_human_review"` → 提示用户到 `user_review_queue.jsonl` 审批
- `run_regression` 失败 → 建议立即回滚（Git tag 见审计日志）
- 找不到 evolve.yaml → 提示用户该 Skill 尚未接入自进化系统

## 相关文件位置

- 配置：`~/.claude/skills/<skill_id>/evolve.yaml`
- 监控：`~/.claude/skills/<skill_id>/monitor_log.jsonl`
- 用例：`~/.claude/skills/<skill_id>/test_cases.json`
- 全局知识库：`~/.claude/skills/skill-evolver/resources/`
- Schema：`~/.claude/skills/skill-evolver/evolve_engine/schemas/`