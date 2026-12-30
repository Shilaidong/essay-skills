# Local Team

Codex 负责拆分任务、审查和验收。局域网中的 DeepSeek 通过官方 Harness CLI 执行命令、修改代码并递归派单。

## Windows 安装

1. 下载或克隆仓库，保留整个 `local-team` 目录。准备 Windows x64、Python 3.11、PowerShell 7、Git、Node.js、npm 和 pnpm。
2. 在 ZCode 中配置一个使用 `deepseek-flash` 的局域网服务。网关地址须为 `http://<局域网 IPv4>/v1`，并支持 Anthropic Messages。安装程序只接受一个匹配的授权配置。没有匹配项或匹配项不唯一时会停止。
3. 双击 [Install-Harness-Team.cmd](windows/Install-Harness-Team.cmd)。程序安装 Skill、官方 dsh 和配套 Python SDK，注册 MCP，然后实际测试文件、终端和子代理。
4. 在 Codex 新对话中输入 `$local-team 测试子代理`。预期三题结果依次为 `391`、`abc` 和 `2 5 9`。

[诊断](windows/Diagnose-Local-Team.cmd) · [真实自检](windows/Test-Local-Team.cmd) · [权限、备份与维护说明](windows/harness-team/README.md)

仅向可信的局域网网关发送获准的项目材料。Windows 的官方工作区写入限制不能完全隔离主机读取和网络连接。不要派发不可信代码，也不要把凭据、运行记录或完整个人目录提交到仓库。

## macOS 和 Linux

保留现有的 Harness 服务，按 [SKILL.md](SKILL.md) 中的原生命令调用。Windows 安装程序仅供 Windows 使用。
