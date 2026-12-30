---
name: local-team-mac
description: 仅用于 macOS 主机。开发、修改代码、测试或修复时，按用户分工调度本地 DGX 的 DeepSeek Harness CLI。支持工具调用、递归子代理、Skill、MCP 和同会话返工。也用于用户指定本地团队或测试子代理。单纯问答、讨论和引用示例不自动派单，用户当次另有指定时依其要求。
---

# 本地开发团队（macOS）

先确认运行 Harness 的主机是 macOS。若使用的是 Windows 主机（`$local-team-windows`），改用对应平台的 Skill，同一任务只派一次。此 Skill 依赖已有的 `harness_team` MCP 或本机 `~/.codex/harness-team/server.py`。缺少两者时说明需要安装 macOS 服务，继续可独立完成的检查。

遵守用户当次指示及委派权限。用户说“你亲自操刀”、不委派或指定其他分工时以当次要求为准。正常开发由 Codex 定架构、拆任务、指挥、整合和验收，本地 DeepSeek 交付实现、测试、修复与配套文档。单模块也按此分工。

## 派单

1. 先明确接口、依赖、允许改动的路径和可运行的验收标准。独立任务分开派，同一模块的协作者可以在一个 Harness 任务中分工。有依赖时先验收上游。
2. 优先调用 `harness_team` 的 `agent_spawn` 或 `agent_batch`。工具列表还未刷新时，用同一服务的命令行入口，向 `python3 -I -B ~/.codex/harness-team/server.py agent_spawn` 的标准输入传一个 JSON 对象，其他工具同理。用安全的 JSON 编码或带引号的 here-document，不把任务字符串拼到命令里。模型由服务固定为 `deepseek-flash`，思考强度 `high`。禁止自动切换其他模型。
3. 每项只提供获准共享的最少材料。排除密钥、敏感信息、内部指令。需要现有文件时同时传 `source` 绝对项目根目录和 `include` 相对路径列表，省略两者会得到空目录。先检查所选文件和脚本。每个主任务独立，内部子代理共享它的副本。要求代理实际运行测试、提交工作目录内的产物并说明结果，避免仅返回建议。
4. 按需指定已审查的 `skills` 和预配置的 `bridges` 名称。默认允许 Bash、文件工具和分配给本任务的本地端口。不要将主机凭据、整个 HOME 或 Codex 配置交给代理。额外出站访问仅在用户授权范围内启用 `network`。递归深度 `depth` 默认 3，设为 0 可禁止 Harness 内置派单。按任务需要明确要求用 `subagent` 并等待结果。
5. 派单者根据工作量、任务依赖、文件冲突和当前负载，自行决定每批派 1 至 8 路。小任务可以只派一路，无需凑满 8 路。独立任务超过 8 项时分批处理。子代理继续派单时也按需决定是否拆分、派出几路。一路用 `agent_spawn`，多路用 `agent_batch`。同一运行目录最多同时执行 8 个主任务。所有层级共用 8 个推理请求名额，超出时排队。

`agent_batch` 示例

```json
{"jobs":[{"task":"实现 bounds.py 的 clamp(x, low, high)。越界取最近边界，low 大于 high 抛 ValueError。调用 subagent 写 test_bounds.py，等待后运行 python3 -m unittest -v，报告覆盖情况与实际测试结果。","depth":1},{"task":"写独立的 health.py，在 127.0.0.1 的 PORT 环境变量指定端口提供 /health，测试返回 OK 后关闭服务。只用 Python 标准库。","ports":1}]}
```

## 指挥与验收

- 保留每个任务的 `id`。`agent_status` 查看状态、端口、工具计数和子代理树。`agent_result` 传 `id` 和 `wait_seconds`（最多 120 秒），未结束就按同一 ID 继续查询，避免重复派发。工具调用次数含尝试，子代理成功以 `children` 的状态和产物为准。
- 检查模型、强度、`status`、`finished_round`、`child_failures` 和错误。完成仅代表 Harness 结束这一轮。检查 `workspace` 中的文件及 `changes`，若 `more_changes` 为真则直接检查目录。拒绝越界修改、敏感文件、异常链接或残缺产物。审查差异、保留用户改动后再合入原项目，独立运行相关测试、构建及场景验证。
- 对可恢复问题定向返工一次。会话存活时用 `agent_message` 传 `id`、`message` 和脱敏错误，按返回的 `round` 等结果。空闲 15 分钟后会话关闭，必要时在新任务中仅复制已审过的文件。用户叫停或验收完毕用 `agent_stop` 释放会话，已完成的轮次和文件会保留。若工具不可用、模型不符或返工仍失败，说明阻碍并保留通过项，继续可独立验收的工作。未经授权不代写主体或换模型。
- 用 `agent_usage` 的 `ids` 去重汇总主任务及下属所有推理。缓存与推理量已含在总量里。覆盖不完整时说明已知小计和覆盖数。区分 DGX 用量与 Codex 用量，缺失时明确说明。交付报告实际通过数、失败原因和限制。

## 自检

用户单独要求“测试子代理”时，用 `harness_team.agent_batch` 或同一服务的 `agent_batch` 命令一次派下列三题。逐项检查实际模型、完成状态和答案，依次应为 `391`、`abc`、`2 5 9`。报告通过数与失败原因，不推断硬件并发度。

```json
{"jobs":[{"task":"只输出 17×23 的积","depth":0},{"task":"将 ABC 转为小写，只输出结果","depth":0},{"task":"将 9、2、5 升序排列，只输出用空格分隔的数字","depth":0}]}
```
