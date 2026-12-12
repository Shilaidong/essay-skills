---
name: gemini-essay-polish
description: |
  用 ego-browser 打开 Gemini 网页，切 Task 模式 + Neon 模型，先让 Gemini 判定稿件的 AI 痕迹（故事性、可阅读性），再按它给出的要点做降 AI 味润色，最后把润色稿回写成本地文件（原稿另存备份）。
  触发：文书已经写完了、想"降 AI 味 / 去 AI 味 / humanize / 润色文书 / 过一遍 Gemini / 让 Gemini 看看是不是 AI 写的 / AI 痕迹检测 / Gemini Neon 润色 / 用 Gemini 改稿"。
  不适用：从零写文书或大改结构（用 bachelor-essay、master-essay）；纯语法校对；翻译；不涉及 Gemini 网页的普通改写。
---

# Gemini 文书降 AI 味

两轮提问：第一轮只诊断，第二轮才动笔。直接跳到润色会让 Gemini 按通用套路重写，原文的细节和金句会被抹平——所以第一轮不能省。

## Inputs to collect

- 稿件文件路径。用户没给就用本轮对话里最近提到的那个稿子；仍然不确定就问一句。
- 稿件语言。英文稿就输出英文正文，Gemini 的中文分析不能混进稿子里。

## Procedure

1. **读原稿**：读全文，记下字数、段落数、每段的核心事件。润色完要拿这三个数核对"结构没变"。

2. **开浏览器**。先跑 `ego-browser skill` 拿到当前版本的用法（版本会变，以它输出为准），然后：

   ```bash
   ego-browser nodejs <<'EOF'
   const task = await taskSpace("gemini 文书润色");
   const page = task.page("p1");
   await page.goto("https://gemini.google.com/app", { timeout: 60000 });
   await page.waitForSelector('loc=role:textbox[name="Enter a prompt for Gemini"]', { timeout: 30000 });
   console.log({ spaceId: task.spaceId, label: page.label, url: await page.url() });
   console.log(await page.snapshot());
   EOF
   ```

   落到历史会话就点侧栏 `New chat`。

3. **Task 模式 + Neon**。输入框下方有 `Chat` / `Task` 两个按钮：点 `Task`，判据是**输入框提示语变成 "Describe a task"**（`aria-pressed=true` 也成立）。页面引导语会 A/B，别拿标题文字当判据。
   模型按钮的 aria-label 是 `Open mode picker, currently <名字>`。点开菜单通常只有 `Everyday help` 和 `Deeper analysis` 两档，要的是后者；Neon 往往已经默认选中，看到 `Selected` 就别重复点。
   Gemini 的代号会换，认准"写作最强那一档"而不是死记 Neon 这个名字。

4. **发第一问**。整篇稿子 + 空行 + 下面这段，一次性贴进同一条消息（别拆成几条发，拆了它就会分段点评）：

   ```
   请你分析，这篇文章是不是 AI 撰写的？一定要精确完整的分析。特别是注意它的故事性以及可阅读性。
   ```

   发送方式：`page.click(输入框)` → `page.keyboard.paste(全文)` → `page.keyboard.press("Enter")`。输入框选择器 `loc=role:textbox[name="Enter a prompt for Gemini"]`。

5. **等回答结束**。两个判据要同时满足：`button[aria-label="Stop response"]` 消失，**并且** `<message-content>` 长度连续 3 次轮询（每次间隔 2-3 秒）不变。只看 Stop 消失不够——按钮撤了正文可能还没渲染完，会读到半截。
   Task 模式首字常要 20 秒以上（先跑规划再落笔），别提前收工。把 Gemini 列出的要点转述 2-4 条给用户，这是第二轮的依据。

6. **发第二问**。只发下面这段，不要再贴一遍原文（上下文里有）：

   ```
   根据以上的这几点，为我润色这篇文书。让它更容易读，AI 味再少一些。注意：不能改变故事的结构，不能改变现在写好的主线，文章里的所有细节都要保留。金句不要全部修改，不突兀就行；该有的金句还得有，可以减少一些。
   ```

7. **取出润色稿**。最后一条 `<model-response>` 里的 `<message-content>` 的 innerText 就是正文：

   ```js
   const text = await page.evaluate(() => {
     const turns = document.querySelectorAll("model-response");
     return turns[turns.length - 1].querySelector("message-content").innerText;
   });
   ```

   写文件前先剥壳：去掉"以下是润色后的版本"这类开场白、去掉 markdown 代码块包裹、去掉结尾的改动说明、去掉开头混进来的思考泄漏（形如 "Wait—remember the formatting rule..." 的自述句）。留下的必须是纯正文，且语言和原稿一致。

8. **回写本地**（覆盖不可逆，先备份）：
   - 原稿复制一份 `<原文件名>-pre-polish.<ext>`
   - 润色稿覆盖原文件
   - 覆盖前四项核对：段落数一致、**人称与叙述视角没变**（常见事故：第一人称被改成 "You smelled..." 之类的第二人称）、每段核心事件和细节都在、字数涨幅不超过原稿 15%（超了就是加戏）。任一项不对就带着具体问题让 Gemini 重来一次。
   - 正文只由 Gemini 改。核对出来的问题退回给它，不要在本地补句子——手改的段落会混进另一种笔触，作者自己读得出。

9. **收尾**：`await task.finish({ keep: [] })`，然后按 Output contract 汇报。

## Output contract

- 本地原文件 = 润色稿；`<原文件名>-pre-polish.<ext>` = 润色前版本。
- 回复里给：Gemini 的诊断要点、实际改了什么（3-5 条，具体到句式/段落）、字数前后对比、备份文件路径。
- 润色稿全文不要贴回对话，用户要的是文件。

## Failure handling

- **权限弹窗 / 登录 / CAPTCHA**：`task.handOff()`，说清楚要用户点哪里，等确认后 `takeOverTaskSpace(spaceId)` 继续。别猜账号、别绕过。
- **第一问只给了结论、没给条目**：追问一次"具体是哪些句子、哪些结构让它像 AI？"，再进第二轮。
- **润色稿被截断**（结尾停在半句）：让它"从最后一句接着往下写"或整篇重发，不要自己补全。
- **结构被改 / 细节被删 / 人称变了**：重来，并把具体问题一起发过去，例如"上一版删掉了第 3 段的自行车细节，请保留原样重写"。
- **中文解说混进英文正文**：要求"只输出英文正文，不要任何中文说明"。
- **页面对不上**（Gemini 改版）：先 `page.snapshot()` 看实际控件，再按语义找按钮；不要凭记忆硬点。

## Windows (win32) platform notes

`ego-browser` 本身跨平台，区别只在 shell：PowerShell 没有 heredoc，用 `ego-browser nodejs -e '<code>'`（代码用单引号包住，内部 JavaScript 字符串用双引号）。路径一律写绝对路径，且脚本不继承 shell 环境变量，需要的值直接写进脚本里。

## Examples

Input: "这篇 PS 写完了，觉得挺好，帮我用 Gemini 降一下 AI 味，文件在 `~/essays/ps-v3.md`"

Output: `ps-v3-pre-polish.md` 备份原稿；`ps-v3.md` 换成润色稿；回复里写：Gemini 指出三处问题（排比过多、结尾感悟太完整、缺少具体场景），共改了 11 处句式、删了 2 处总结句、保留 3 个金句，字数 612 → 634。
