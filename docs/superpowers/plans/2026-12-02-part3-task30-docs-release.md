# gemini-win-bridge 实施计划 · 第 3 部分 · Task 30：README（中英双语）、W-01～W-14 对照表、已知限制、端到端清单、Release

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付任务书 §7 的文档项：双语 README 用户手册、第 4 章逐项完成情况对照表（附测试/实测记录）、已知限制清单；给出 §6 的 10 步端到端验收清单供用户执行；推送 tag 发布 Release。

**Spec:** 任务书 §6、§7、§8；§3.8 自启（计划任务，默认关闭）；§2.7 hostname 绑定提示；§2.8 注册流程。

**Files:** Create `README.md`（英文为主，文首给 `README.zh-CN.md` 链接）, `README.zh-CN.md`, `docs/acceptance.md`（W-01～W-14 对照表 + 端到端清单 + 已知限制）, `docs/images/`（可选截图，无则不放）; Modify `LICENSE`（MIT，Task 1 已建，核对年份与版权人）

**洁净室：** 文档中只引用 MCP 规范、Gemini 自定义连接器官方帮助页与所用依赖的官方文档；不提及、不链接任何同类项目。

### README 结构（两份文件章节一一对应）

1. **标题与一句话介绍**：Windows 原生 MCP 桥，让网页版 Gemini 读写本地文件、运行命令；三种远程连接方式；危险命令须 owner 批准
2. **功能特性**（8 条）：12 个工具；工作区白名单 + 敏感路径黑名单；危险命令拦截（Git Bash / PowerShell / cmd 三套语法）；owner 审批页 `/web`；会话写认领；审计；Code Mode（`execute`）；OAuth 2.1；TUI 向导；单文件 exe
3. **要求**：Windows 11（10 亦可）、Python 3.12+（仅源码安装需要）、Git for Windows（默认 shell）；可选 Tailscale 或 cloudflared
4. **安装**：A）下载 Release `gwb-windows-x86_64.exe` 改名 `gwb.exe` 放入 PATH；B）源码 `pip install git+https://github.com/<owner>/gemini-win-bridge` 或 `uv tool install`
5. **快速开始**（5 步）：`gwb`（向导）或 `gwb init --workspace D:\code --connect local` → `gwb doctor` → `gwb serve` → 在 Gemini 注册连接器（`gemini.google.com/customize/connectors` → 新建 → 粘贴 MCP URL → **Client ID / Secret 留空** → 授权页输入 owner 口令）→ 在对话中 `@连接器`
6. **连接模式**表：与任务书 §2.7 四行一致（含 trycloudflare 地址每次重启会变；Tailscale 需在管理后台开启 Funnel 与 HTTPS 证书；**Google 按 hostname 绑定连接器，同一 hostname 只挂一个**）
7. **配置**：`gwb config show|set`，键表（`workspace`、`connect`、`listenPort`、`listenHost`、`publicBaseUrl`、`shell`、`language`、`holdMs`），配置目录位置
8. **命令参考**：11 个子命令各一行
9. **工具一览**：12 个工具名 + 一句话
10. **安全模型**：白名单/黑名单（任务书 §2.6.2 的主目录清单：`.ssh`、`.gnupg`、`.aws`、`.kube`、`.docker`、`.gemini`、`.azure`、`.password-store`、`.config/gh`、`.config/gcloud`、`.config/configstore`、`.config/op`、`.local/share/keyrings`、`.netrc`、`.git-credentials`、`.pypirc`、`.npmrc`，加 `%APPDATA%\Microsoft\Credentials`、`%LOCALAPPDATA%\Microsoft\Credentials` 与本程序配置目录）；危险命令类别；审批流程（拒绝 → `/web` 批准 → `Confirm=true` 重试，5 分钟内、一次性）；stdio 模式危险命令永不可用；审计记录保留 200 条
11. **可选自启**（默认关闭）：`schtasks /create /tn "gwb serve" /tr "\"C:\path\gwb.exe\" serve" /sc onlogon`，说明这是前台进程被计划任务拉起、输出不可见；卸载命令 `/delete`
12. **故障排查**：`doctor` 全绿但 Gemini 连不上 → 检查 hostname 是否已挂另一个连接器（401）；隧道模式 401 → 重新授权（重启后 token 失效，已知限制）；`port taken` → 自动换端口，以 `gwb status` 为准；Code Mode `SnippetRejected` → 只允许白名单内建名、`await` 只能用在 `tools.*`；长路径 → 开启系统 `LongPathsEnabled`
13. **卸载**：`gwb stop` → 删除 `%USERPROFILE%\.gemini-win-bridge` → 删除 exe/`pip uninstall gwb` → 如配置过自启 `schtasks /delete /tn "gwb serve"`
14. **开发**：`uv sync`、`uv run pytest -q`、`uv run python scripts/build_exe.py`；许可 MIT

### `docs/acceptance.md`

- **W-01～W-14 对照表**：三列——条目 / 实现位置（模块）/ 证据（测试文件与用例名，或「手工实测：日期 + 结果」）。由实现者在本任务末尾按真实测试填写；手工项先标 `待实测`
- **端到端清单**（任务书 §6 的 10 步，逐步写「操作 / 预期 / 勾选框」）：
  1. 源码与 exe 各启动一次，`doctor` 全绿
  2. Gemini 注册成功，`server_info` 返回正确地址与工作区
  3. 真实项目：`list_dir`、`read_file`、`grep_search`、`find_by_name`、`edit_file`、`run_command`（`git status` + 一条测试命令）
  4. 一次多文件批量操作走 `execute`
  5. 危险命令（Git Bash `rm -rf`、PowerShell `Remove-Item -Recurse -Force`）被拒 → `/web` 批准 → `Confirm=true` 重试成功
  6. `%USERPROFILE%\.ssh` 被拒；工作区外写路径被拒
  7. 两个 Gemini 会话先后写同一文件，第二个被拒
  8. Tailscale 与 Cloudflare 各走通一次（注册、调用、重启后地址更新）
  9. 重启后配置/口令/审批行为符合预期；`stop` 干净停服无残留子进程
  10. 卸载清理无残留服务与计划任务
- **已知限制**（至少覆盖）：
  - OAuth 的授权码与 token 仅在内存：服务重启后 Gemini 需重新授权一次；客户端注册（`clients.json`）持久化
  - trycloudflare 地址每次重启变化；Tailscale 地址稳定但需管理后台开启 Funnel
  - Google 按 hostname 绑定连接器，同一 hostname 只能挂一个
  - 危险命令拦截覆盖任务书 §2.6 列举的形态及计划 D1–D3 的保守补充，**无法穷举**：别名函数、下载后执行的脚本内容、编码混淆过的 PowerShell 之外的不常见变形可能漏判；`-Force` 单独不算递归删除（D2）
  - stdio 模式没有审批页，危险命令永远不可用
  - Code Mode 单次执行最多 64 次工具调用、6 个并发、120 s、总输出 10 MB；stdout 只能走协议通道，`print` 输出到日志
  - 审批 5 分钟过期、最多 64 条待处理；会话 2 小时闲置清理
  - 长路径：manifest 已声明 `longPathAware`，系统策略关闭时仍可能失败
  - 文本文件按 UTF-8 读取（带 BOM 自动去除）；非 UTF-8 文本按二进制拒绝读取
  - Windows 上 `taskkill /T` 终止进程树是强杀，进程无机会清理临时文件
  - 读文件单次最多 800 行 / 45 KB；命令输出 10 KB

### 测试场景

- [ ] 文档测试 `tests/test_docs.py`：`README.md` 与 `README.zh-CN.md` 的二级标题数量相等；两份 README 都含 12 个工具名、11 个子命令名（`init setup doctor status password url stop config serve stdio` + `config` 的三个子项）、`gwb-windows-x86_64.exe`、`gemini.google.com/customize/connectors`、`Client ID`（或中文「留空」）、`LongPathsEnabled`
- [ ] `docs/acceptance.md` 含 `W-01` 到 `W-14` 共 14 行、端到端 10 步、「已知限制」章节
- [ ] 洁净室自检：在仓库内 `grep -ri "luckfu\|gemini-hands"` 无结果（CI 中作为脚本 `scripts/check_cleanroom.py` 跑；本任务新增）

### Release

1. 文档完成后提交；`git tag v0.1.0`；`git push origin main --tags`
2. CI 跑 `test → build → release`，Release 资产 `gwb-windows-x86_64.exe`
3. 把 Release 链接与 `docs/acceptance.md` 的手工项交给用户，按端到端清单逐项执行并回填

**验收：** `uv run pytest tests/test_docs.py -q` 全绿；CI 三任务通过；Release 页面存在资产。提交 `docs: bilingual README, acceptance matrix and known limitations`。
