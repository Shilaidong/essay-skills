# Windows 本地开发团队

在 Codex 新对话输入 `$local-team-windows 测试子代理`。三题的预期结果是 `391`、`abc`、`2 5 9`。开发时说明项目目录、允许的修改和验收标准。比如“$local-team-windows 在本项目的 src 和 tests 副本里修复空输入问题，运行测试，先给我看差异”。

## 日常维护

| local-team-windows 目录的程序 | 作用 |
|---|---|
| Install-Harness-Team.cmd | 安装或修复 Skill、配套 SDK、运行时及 MCP，随后执行真实模型与文件验收 |
| Install-Local-Team.cmd | 同步 Windows Skill，升级受管的旧入口，保留服务和 MCP 配置 |
| Diagnose-Local-Team.cmd | 校验开发工具、官方 CLI、SDK、MCP 注册、ZCode 匹配与模型列表 |
| Test-Local-Team.cmd | 做诊断，再实际验证三路并发、代码编写、PowerShell、同会话返工、子代理及授权的 Skill 和 MCP |
| Rollback-Local-Team.cmd | 校验安装后文件未被改动，恢复最近一批受管文件，保留 Python 环境和历史任务 |

双击即可运行。自动化调用时可传 `--quiet` 免去最后的暂停。安装流程只在本机缺少所需配套运行时或运行时损坏时访问 PyPI。安装备份保存在 `%LOCALAPPDATA%\LocalTeam\backups`。配置已正确注册时不重写 config.toml。若检测到相同名称的其他 MCP 服务，安装器会保留现状并报错。

## 执行与授权

- 使用 `%USERPROFILE%\.codex\harness-team\.venv` 中的官方 Python SDK 和配套 dsh。仅走匹配 ZCode 地址的局域网标准网关。代理进程保管实际密钥，dsh 只使用本任务的随机本地通行值。不会回退到其他模型或公网模型。
- 每个任务都有单独的 `%LOCALAPPDATA%\LocalTeam\runs\<id>\work`。子代理共享该目录。默认空目录，指定 `source` 和 `include` 才复制项目。不同主任务的同名文件不会互相覆盖。合并由 Codex 检查差异和源文件当前状态后进行，不自动回写。
- 默认递归深度 3，`depth=0` 禁止继续委派。每批 1 至 8 个主任务。机器上同一用户同一运行目录的各进程通过文件锁共享 8 个主任务名额和 8 个推理请求名额。空闲等待返工的会话释放主任务名额，并保留 15 分钟。单轮默认 2 小时，`timeout_seconds` 可设 1 秒至 7 天。服务需要更长时间时应让阶段性工作由多轮完成。
- 使用官方 Windows `workspace-write`。授权只覆盖任务副本和私有临时目录。宿主用户配置、Git 全局身份、包管理器配置和开发缓存不主动传给工具。官方 Windows ACL 对进程读取、网络和硬链接的限制不完整，不能用作不可信代码的隔离环境。默认关闭 npm 与 pip 在线依赖获取。只有用户授权才传 `network: true`，并明确限定用途。不要允许系统修改、外部发布、读取私人文件或未经确认的不可逆操作。
- 使用 PowerShell 7。命令直接执行，例如 `python -B -m unittest -v`，尽量避免管道捕获外部进程。开发服务用 `ports: 1`，读取 `$env:PORT`，仅监听 127.0.0.1，使用 pwsh 的 `run_in_background`。分配时检查可绑定性，启动前其他软件仍可能占用该端口。结束后用 `agent_stop` 关闭会话和进程树。不要全局结束 Python 或 dsh。
- 只信任按名称选中的技能和预配置的桥。自检的本地 `local-check` 技能和 MCP 随服务安装，仅校验给定标签。其他 Skill 可按名称从 `~/.agents/skills`、`~/.codex/skills` 选择。需先审查文件。额外来源可在服务目录创建个人 `access.json`，顶层 `skills` 将名称映射到绝对技能目录，`bridges` 将名称映射到官方 mcp-manager 的 `stdio` 或 `streamable-http` 配置。禁止在文件或参数中放入密钥。stdio 只使用可信的绝对程序路径。远程桥仅使用 HTTPS，回环服务允许 HTTP。不要从工作项目自动导入服务。禁止代理自行安装宿主插件、启动定时任务或外部搜索。
- `agent_status`、`agent_result`、`agent_stop` 允许单个 id 或 ids 列表。一次等待最长 120 秒。失败时先看状态、是否关闭和诊断。未关闭的已结束轮次可由 `agent_message` 提交定向返工，检查 `finished_round`。任务的 `state.json` 为当前状态，`result-N.json` 存放已完成轮次。已停止不会抹掉历史轮次和产物。
- `agent_usage` 按根任务去重，包含其全部后代。session_breakdown 来自 SDK 的单会话用量，不能再加到 dgx 总数上。覆盖数不足时只能报告已测小计。Codex 用量不从 DGX 推算。
- `requests.jsonl` 记录请求时间、字段名、响应类型、模型、用量和强度。`events.jsonl` 记录会话关系和工具调用元数据。`diagnostic.json` 仅在网关异常时出现。任务文本、正式会话历史和代码保存在本机运行目录，可能包含私有内容，请勿整包上传。

## 命令行备用入口

PowerShell 调用已安装 Skill，使用 UTF-8 标准输入。首次返回任务 ID 后按同一 ID 查询。切勿重复派发尚未确定状态的任务。

```powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$runner = Join-Path $HOME '.agents\skills\local-team-windows\scripts\harness.py'
$job = @{task='只输出 17×23 的积';depth=0} | ConvertTo-Json -Compress | python -I -B -X utf8 $runner agent_spawn | ConvertFrom-Json
@{id=$job.id;wait_seconds=120} | ConvertTo-Json -Compress | python -I -B -X utf8 $runner agent_result
```

完整客户端仍以 MCP 为首选。若旧对话缓存了旧参数列表，使用上述备用入口或新开对话。本目录 Windows 服务使用 Win32 作业对象与文件锁，勿复制去覆盖 Mac 的服务。
