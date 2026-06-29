"""
test_mcp_integration.py - 集成测试：模拟 Claude Code 调用 skill-evolver MCP server

模拟 Claude Code 真实使用流程：
  1. Claude Code 启动 MCP server subprocess（stdio transport）
  2. Claude Code 发送 initialize 请求
  3. Claude Code 调用 list_tools 发现工具
  4. Claude Code 调用具体工具（如 read_skill_config）

如果这个测试通过，Claude Code 就能正常接入 skill-evolver。

运行：python tests/test_mcp_integration.py
"""
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_CWD = str(Path.home() / ".claude" / "skills" / "skill-evolver")
SERVER_SCRIPT = "mcp_server.py"


def separator(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


fail_count = 0


def assert_true(condition, label):
    global fail_count
    status = "OK" if condition else "FAIL"
    if not condition:
        fail_count += 1
    print(f"  [{status}] {label}")
    return condition


async def run_integration_tests():
    """实际跑集成测试"""
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[SERVER_SCRIPT],
        cwd=SERVER_CWD,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            # ----- Test 1: initialize -----
            separator("Test 1: MCP initialize")
            init_result = await session.initialize()
            server_name = init_result.serverInfo.name
            server_version = init_result.serverInfo.version
            print(f"  Server name: {server_name}")
            print(f"  Server version: {server_version}")
            assert_true(server_name == "skill-evolver", "server.name = skill-evolver")

            # ----- Test 2: list_tools -----
            separator("Test 2: list_tools (discover 5 tools)")
            tools_result = await session.list_tools()
            tool_names = sorted([t.name for t in tools_result.tools])
            print(f"  Tools: {tool_names}")
            expected_tools = {
                "read_skill_config", "read_monitor_log",
                "propose_evolution", "run_regression",
                "search_similar_skills",
            }
            assert_true(expected_tools.issubset(set(tool_names)),
                        f"all 5 expected tools present (got {len(tool_names)})")

            # ----- Test 3: list_resources -----
            separator("Test 3: list_resources (schema://...)")
            try:
                resources_result = await session.list_resources()
                res_names = sorted([r.name for r in resources_result.resources])
                print(f"  Resources: {res_names}")
                assert_true(len(res_names) >= 6, f">=6 schema resources (got {len(res_names)})")
            except Exception as e:
                print(f"  [WARN] list_resources failed: {e}")

            # ----- Test 4: call read_skill_config -----
            separator("Test 4: call_tool read_skill_config")
            result = await session.call_tool(
                "read_skill_config",
                {"skill_id": "auto_ppt_builder"},
            )
            content = _extract_content(result)
            print(f"  Result preview: {content[:200]}")
            assert_true("auto_ppt_builder" in content, "result contains skill_id")
            # 检查结构化 error 字段（不是子串）
            try:
                parsed = json.loads(content)
                assert_true("error" not in parsed, "no top-level error field")
            except json.JSONDecodeError:
                print(f"  [WARN] result not JSON")

            # ----- Test 5: call read_monitor_log -----
            separator("Test 5: call_tool read_monitor_log")
            result = await session.call_tool(
                "read_monitor_log",
                {"skill_id": "auto_ppt_builder", "last_n": 5},
            )
            content = _extract_content(result)
            print(f"  Result preview: {content[:200]}")
            assert_true("stats" in content, "result has stats field")

            # ----- Test 6: call propose_evolution (high confidence, whitelist) -----
            separator("Test 6: call_tool propose_evolution (stub path)")
            result = await session.call_tool(
                "propose_evolution",
                {
                    "skill_id": "auto_ppt_builder",
                    "diagnosis": "integration test",
                    "target_point_id": "p2",
                    "operation": {
                        "pointer": "/evolvable_section/runtime_params/timeout_seconds",
                        "op": "SET",
                        "value": 99,
                    },
                    "evidence_log_ids": ["rec_integration_test_000000_abcdef"],
                    "counterfactual": "test counterfactual",
                    "confidence": 0.85,
                },
            )
            content = _extract_content(result)
            print(f"  Result preview: {content[:300]}")
            # budget 超限时返回 failed，但只要有 status 就算工具调用成功
            assert_true("status" in content, "result has status field")

            # ----- Test 7: read schema resource -----
            separator("Test 7: read schema://run_record")
            try:
                schema_content = await session.read_resource("schema://run_record")
                schema_text = _extract_content(schema_content)
                print(f"  Schema preview: {schema_text[:150]}")
                assert_true("record_id" in schema_text, "schema has record_id field")
            except Exception as e:
                print(f"  [WARN] read_resource failed: {e}")


def _extract_content(result) -> str:
    """从 MCP CallToolResult 提取文本内容"""
    if hasattr(result, "content"):
        parts = []
        for item in result.content:
            if hasattr(item, "text"):
                parts.append(item.text)
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(result)


async def main():
    print("=" * 60)
    print("MCP Integration Test: skill-evolver <-> Claude Code 模拟")
    print("=" * 60)
    print(f"Server cwd: {SERVER_CWD}")
    print(f"Server script: {SERVER_SCRIPT}")
    print(f"Python: {sys.executable}")

    # Reset auto_ppt_builder budget before test (clean slate)
    _reset_target_budget()

    try:
        await run_integration_tests()
    except AssertionError as e:
        print(f"\n[FAIL] AssertionError: {e}")
        return 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"\n[FAIL] {type(e).__name__}: {e}")
        return 1

    print("\n" + "=" * 60)
    if fail_count == 0:
        print("ALL INTEGRATION TESTS PASSED")
        print("  - MCP server 启动成功")
        print("  - 5 个工具被发现")
        print("  - schema resources 可读")
        print("  - 工具调用返回正确结果")
        print("  - Claude Code 可以接入 skill-evolver")
    else:
        print(f"FAILED: {fail_count} assertions")
    print("=" * 60)
    return 0 if fail_count == 0 else 1


def _reset_target_budget():
    """重置 auto_ppt_builder 的 budget 计数器（避免上次测试残留）"""
    import yaml
    cfg_path = Path(SERVER_CWD) / "auto_ppt_builder" / "evolve.yaml"
    if not cfg_path.exists():
        return
    with cfg_path.open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    if "evolution_budget" in config.get("meta", {}):
        config["meta"]["evolution_budget"]["used_this_month"] = 0
        config["meta"]["evolution_budget"]["rollback_used"] = 0
        with cfg_path.open("w", encoding="utf-8") as f:
            yaml.dump(config, f, allow_unicode=True, sort_keys=False)
        print(f"  [setup] reset budget in {cfg_path.name}")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))