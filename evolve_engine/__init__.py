"""
skill-evolver 自进化引擎核心模块

模块结构：
- monitor:        监控埋点
- atom_ops:       原子操作执行器
- quick_fix:      快速通道（无 LLM）
- complex_channel: 复杂通道（LLM 驱动）
- regression:     回归测试
- rollback:       回滚管理
- budget:         预算管理
- audit:          审计日志
- pii:            PII 脱敏
- vector_index:   FAISS 索引
- search:         跨技能检索
- strategy_gc:    策略归档

PoC 阶段 2：仅实现 MCP server 入口（mcp_server.py）所需的最小子集
"""
__version__ = "0.2.0"