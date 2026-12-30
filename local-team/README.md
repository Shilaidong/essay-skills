# Local Team

按运行 Harness 的主机选择一个版本。Codex 负责拆分、整合和验收。本地 DeepSeek 执行开发与测试。

| 主机 | 安装内容 | 新对话自检 |
| --- | --- | --- |
| macOS | 将 [local-team-mac](../local-team-mac) 放到 `~/.agents/skills/`，沿用 Mac 上已有的 Harness 服务 | `$local-team-mac 测试子代理` |
| Windows | 按 [local-team-windows 安装说明](../local-team-windows/README.md) 安装或升级 | `$local-team-windows 测试子代理` |

## 已有项目

以前的 `$local-team` 和项目里的 `local-team/SKILL.md` 引用仍可使用。[兼容入口](SKILL.md) 优先选择同级目录下对应主机的版本。单独保留旧入口时也可直接调用原有服务。新安装只需对应的平台版。已有 Linux 用户可沿用兼容入口与原有 `python3` 服务。

两个平台使用不同的 Skill 名称和安装目录，各自调用本机的 `harness_team`。不要在不同系统间同步服务目录、虚拟环境、凭据或 MCP 的绝对路径。两端同时使用一台 DGX 时，各自的本地并发限制独立计数，实际共享模型服务容量。
