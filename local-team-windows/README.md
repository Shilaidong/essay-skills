# Local Team for Windows

Codex 负责拆分任务、审查和验收。局域网中的 DeepSeek 通过官方 Harness CLI 执行命令、修改代码并递归派单。

## Windows 安装

1. 下载或克隆仓库，保留整个 `local-team-windows` 目录。准备 Windows x64、Python 3.11、PowerShell 7、Git、Node.js、npm 和 pnpm。
2. 在 ZCode 中配置一个使用 `deepseek-flash` 的局域网服务。网关地址须为 `http://<局域网 IPv4>/v1`，并支持 Anthropic Messages。安装程序只接受一个匹配的授权配置。没有匹配项或匹配项不唯一时会停止。
3. 双击 [Install-Harness-Team.cmd](Install-Harness-Team.cmd)。程序安装 Skill、官方 dsh 和配套 Python SDK，注册 MCP，然后实际测试文件、终端和子代理。
4. 在 Codex 新对话中输入 `$local-team-windows 测试子代理`。预期三题结果依次为 `391`、`abc` 和 `2 5 9`。

[诊断](Diagnose-Local-Team.cmd) · [真实自检](Test-Local-Team.cmd) · [权限、备份与维护说明](harness-team/README.md)

## 已安装 Windows 服务

已有可用的 Windows Harness 时，可单独运行 [Install-Local-Team.cmd](Install-Local-Team.cmd)。它将三个 Skill 文件安装到 `%USERPROFILE%\.agents\skills\local-team-windows`，保留原有服务和 MCP 配置。全新安装使用 `$local-team-windows`。

旧版 Windows 安装器登记且未修改的 `local-team/SKILL.md` 会变成兼容入口，继续支持 `$local-team`。自定义的旧入口保持原样。`local-team-mac` 目录不在安装或回滚范围内。

仅向可信的局域网网关发送获准的项目材料。Windows 的官方工作区写入限制不能完全隔离主机读取和网络连接。不要派发不可信代码，也不要把凭据、运行记录或完整个人目录提交到仓库。
