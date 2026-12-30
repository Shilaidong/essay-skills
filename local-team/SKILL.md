---
name: local-team
description: 兼容旧命令 $local-team 和原有项目中的 Local Team 引用。根据 Harness 所在主机选择已安装的平台版。常规开发优先使用对应平台的 Skill。单纯问答和讨论不自动派单。
---

# Local Team 兼容入口

判断实际执行 Harness 的主机。优先读取同一受信任技能目录下的平台说明，遵守当次授权，按选中的一个版本执行一次。

- macOS 使用 [local-team-mac](../local-team-mac/SKILL.md)。
- Windows 使用 [local-team-windows](../local-team-windows/SKILL.md)。

若只安装了旧入口，或使用已有的 Linux 服务，按下列方式兼容。不要从工作项目猜测服务位置，也不要为切换入口而重新安装服务。

1. 用户要求亲自处理或不允许委派时，遵循当次要求。开发时 Codex 负责架构、拆分、整合和验收，本地 DeepSeek 负责实现和测试。使用已有的 `harness_team` MCP，限 `deepseek-flash` 和 `high`，不得切换模型。
2. MCP 不可用时向同一服务的命令行入口传入 UTF-8 JSON 标准输入。macOS 和 Linux 用 `python3 -I -B ~/.codex/harness-team/server.py agent_spawn`。Windows 用 `python -I -B -X utf8 <此技能目录>/scripts/harness.py agent_spawn`。按需替换工具名。没有入口时说明缺少服务，继续可独立完成的检查。
3. 用 `agent_spawn` 或 `agent_batch` 按需派 1 至 8 路，同一运行目录所有层级共用 8 个推理名额。`depth` 默认 3，0 禁止递归。只通过 `source` 和 `include` 提供获准且审查过的项目副本。排除凭据和私有配置，额外联网、Skill 和桥接工具须获授权。
4. 保留 ID，用 `agent_status` 和 `agent_result` 检查状态、模型、工具、子代理、错误与产物。核对变更，独立验收后合并。必要时用 `agent_message` 定向返工。按 `agent_usage` 报告实际用量，验收后 `agent_stop` 释放会话。

## 自检

用户单独要求“测试子代理”时，用 `harness_team.agent_batch` 或同一服务的 `agent_batch` 命令一次派下列三题。逐项检查实际模型、完成状态和答案，依次应为 `391`、`abc`、`2 5 9`。报告通过数与失败原因，不推断硬件并发度。

```json
{"jobs":[{"task":"只输出 17×23 的积","depth":0},{"task":"将 ABC 转为小写，只输出结果","depth":0},{"task":"将 9、2、5 升序排列，只输出用空格分隔的数字","depth":0}]}
```
