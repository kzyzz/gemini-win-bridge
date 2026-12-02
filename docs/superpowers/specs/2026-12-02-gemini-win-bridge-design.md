# gemini-win-bridge 设计文档

> 日期：2026-12-02
> 依据：《Windows 原生版 Gemini 本地助手 —— 第三方开发任务书》v2.0（下称「任务书」）。
> 洁净室规则：只依据任务书、MCP 公开协议文档与所用第三方库官方文档实现；不阅读、不复制任何同类项目源码。

## 1. 目标与边界

Windows 原生 MCP 服务，让网页版 Gemini 通过 HTTPS 隧道读写本机项目文件、执行命令、批量操作。具体目标、非目标以任务书第 1 章为准。

命名约定（全文统一）：

| 项 | 值 |
|---|---|
| 包名 / 仓库名 | `gemini-win-bridge` |
| Python 包 | `gwb` |
| CLI 短命令 | `gwb` |
| 单文件产物 | `gemini-win-bridge.exe` |
| 配置目录 | `%USERPROFILE%\.gemini-win-bridge`（环境变量 `GWB_CONFIG_DIR` 覆盖） |
| OAuth scope | `gemini-win-bridge` |
| 许可证 | MIT |

## 2. 用户已确认的决定（2026-12-02）

1. **交付节奏**：按任务书第 5 章顺序一口气完成全部 7 个阶段，最后一次总验收。
2. **仓库位置**：`D:\Projects\gemini-win-bridge`。
3. **本地模式审批**：危险命令在任何连接模式下都必须经 owner 批准。`connect=local`（serve，HTTP 可达）在 `http://127.0.0.1:<port>/web` 批准后以 `Confirm=true` 重试；stdio 模式没有 HTTP 服务，危险命令永远不可用，拒绝信息中明确说明原因并建议改用 `serve`。
4. 默认 shell Git Bash、Python 3.12+ 源码安装 + PyInstaller 单文件、顺序使用不做并发协调、从零实现——沿用任务书 3.2 节。

## 3. 环境

- Python 3.12+（开发环境用 uv 创建 3.12 虚拟环境）。
- 依赖：`mcp>=2.3,<3`、`textual>=8.2.8`、`uvicorn`；`pydantic`、`starlette` 由 SDK 间接引入。开发依赖：`pytest`、`pyinstaller`。不引入 `psutil`、WSL、Docker 或常驻服务。
- 已核实的 SDK 能力（`mcp` 2.3.0 公开文档）：`MCPServer.streamable_http_app()` 支持 `transport_security`、`auth`、`token_verifier`、`auth_server_provider`、`custom_starlette_routes`、`session_idle_timeout`；`AuthSettings.validate_token_resource`；`TransportSecuritySettings(allowed_hosts, allowed_origins)`。

## 4. 架构

```
gwb/
├─ cli.py                 # 子命令入口与参数解析
├─ config.py              # config.json 加载/校验/写入
├─ constants.py            # 名称、路径、限制值
├─ i18n/                  # 中英文案，language 切换
├─ doctor.py              # 环境自检
├─ single_instance.py     # PID 文件 + 进程探活
├─ server/
│  ├─ app.py              # 组装 MCPServer、instructions、schema 清洗
│  ├─ http_app.py         # streamable_http_app + 自定义路由 + 会话中间件
│  ├─ stdio_app.py        # stdio 模式
│  └─ schema.py           # Gemini 兼容清洗
├─ tools/                 # 11 个工具 + server_info，全部走 dispatcher
│  ├─ dispatcher.py
│  ├─ files.py  search.py  commands.py  codemode.py  info.py
├─ files/
│  ├─ paths.py            # 绝对路径判定、\\?\ 前缀、realpath、大小写不敏感比较
│  ├─ read.py  write.py  edit.py  search.py
├─ commands/
│  ├─ runner.py           # 进程创建、输出捕获、任务生命周期
│  ├─ tasks.py            # 任务表、保留策略
│  └─ signals.py          # 唯一允许出现信号相关调用的模块
├─ security/
│  ├─ guard.py            # 入口：按 shell 选解析器，产出判定
│  ├─ parser_posix.py  parser_powershell.py  parser_cmd.py
│  ├─ rules.py            # 规则表（名称 + 参数模式 → 类别 + 原因）
│  └─ approvals.py        # 审批创建/消费/过期
├─ runtime/
│  ├─ session.py          # mcp-session-id → 会话；闲置清理
│  ├─ claims.py           # 写路径认领
│  └─ audit.py             # 活动记录
├─ codemode/
│  ├─ manager.py          # 执行表、限制、子进程启动
│  ├─ worker.py           # 子进程入口
│  ├─ sandbox.py          # AST 校验 + 裁剪 builtins
│  └─ protocol.py         # JSON 行协议编解码
├─ auth/
│  ├─ oauth.py            # OAuthAuthorizationServerProvider 实现
│  └─ owner.py            # owner 口令生成/校验
├─ web/                   # /web/login、/web、/web/approve、/web/deny、/web/kill、/healthz
├─ tunnels/               # tailscale、cloudflared
└─ tui/                   # textual 向导与主界面
```

数据流：Gemini → 隧道 → `127.0.0.1:7676/mcp` → SDK 路由 → 会话中间件（把 `mcp-session-id` 放入 contextvar）→ `dispatcher` → 工具 → 安全层 / 运行时 / 文件层 / 命令层。所有工具调用经 dispatcher 记审计。

## 5. 关键设计决策

### 5.1 Code Mode 的工具回调（方案 A）

子进程与主服务之间走 stdin/stdout 的 JSON 行协议：子进程内 `tools.<name>(args)` 向主服务发请求，主服务在**同一 dispatcher** 中以发起会话的身份执行，因此认领、白名单、黑名单、审计全部复用。子进程环境只有 `PATH` 与 `PYTHONIOENCODING=utf-8`。

否决方案 B（子进程作为 MCP 客户端连回本服务）：stdio 模式不可用、需绕 OAuth、会话归属混乱。

### 5.2 Code Mode 防护（两层）

- **AST 放行规则**（写入测试）：允许 `await tools.<工具名>({字面量})`、`return`、`if/for/while/try`、推导式、普通赋值与表达式；禁止 `import`、任何以 `__` 开头的名字或属性、下划线开头的属性访问、`open/eval/exec/compile/__import__/globals/locals/getattr/setattr/vars/input/breakpoint/help` 等名字、对非 `tools` 对象的属性访问中不在白名单内的方法（白名单为 str/list/dict/set/tuple/int/float/bytes 的公开方法及 `json` 模块的 `loads/dumps`）。违反即拒绝，不启动子进程。
- **裁剪 builtins**：子进程执行时注入受限 `__builtins__`（无 `open`、`__import__`、`file` 等），第二层兜底。

### 5.3 进程创建与终止（W-01/W-02/W-03）

- 普通命令：`[shell, "-c", cmd]`，`creationflags=CREATE_NEW_PROCESS_GROUP`（允许向组发 CTRL_BREAK 优雅终止）。
- 守护进程：`CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`（无控制台、独立于父进程会话，父进程退出时不被连带关闭）。
- 终止顺序：向进程组发 CTRL_BREAK → 等待 3 秒 → `taskkill /PID <pid> /T /F`（整棵树）→ 仍存活则对进程自身 `kill()` 作最后兜底。选 `taskkill` 而非 Job Objects：零依赖、PyInstaller 下无 ctypes 结构体风险。

### 5.4 路径（W-04/W-08/W-13）

1. 拒绝相对路径（接受盘符路径、正反斜杠、UNC）。
2. 超过 240 字符的路径加 `\\?\` 前缀（UNC 用 `\\?\UNC\`）；PyInstaller manifest 同时声明 `longPathAware`。
3. 白名单/黑名单/认领判定统一用 `resolve_real()`（`os.path.realpath` 后 `os.path.normcase`），大小写不敏感；subst 盘符与 8.3 短名经 realpath 自然归一。
4. 敏感路径同时检查原始归一化路径与真实路径。

### 5.5 文件写入（W-05/W-06/W-07）

- 原子写：同目录 `.{name}.{随机}.{原后缀}.tmp` → 写入 → `flush` + `fsync` → `os.replace`。符号链接先解析到真实目标再替换。失败清理临时文件。
- 只读文件：覆盖写前检测只读属性，**报错并保留原文件**（不产生半截文件）；新建文件不设置只读。
- 追加：以 `a` 模式打开；文件非空时读最后一字节，非 `\n` 则先补换行。
- 编辑：严格 UTF-8 解码，失败报错不动文件；直接匹配失败则 CRLF→LF 归一化后匹配；写回恢复原换行风格与 BOM。

### 5.6 危险命令拦截（W-14）

- `guard.py` 按配置的 shell 选择主解析器：`git-bash` → POSIX；`powershell` → PowerShell；`cmd` → cmd。
- POSIX 解析器：自写词法器（单引号、双引号、ANSI-C 引号 `$'...'` 含 `\x` 与八进制）→ 递归分析：分隔符与管道拆分、`$()`/反引号递归、`$VAR`/`${VAR}` 仅展开 HOME/PWD/OLDPWD 并递归检查、花括号展开上限 64、剥离包装器（`sh -c`、`bash -c`、`env`、`sudo`、`time`、`nohup`、`command`、`exec`、`powershell -Command/-EncodedCommand/-File`、`cmd /c`）；深度上限 4，超限按可疑处理。
- `-EncodedCommand` base64 解码失败直接拒绝。
- 规则表 `rules.py`：每条规则 = 命令名匹配 + 参数模式 → 类别 + 原因文案。类别：删除销毁、磁盘分区、电源、git 危险操作（含环境变量与配置键注入）、`find -exec` 族、`xargs`；cmd 补充 `del /s /q`、`rmdir /s /q`、`format`、`shutdown /s`、`reg delete`；PowerShell 补充 `Remove-Item -Recurse -Force`、`Format-Volume`、`Stop-Computer`、`Restart-Computer`、`Invoke-Expression`、`Clear-RecycleBin`、`diskpart`。
- 审批：拒绝 → 生成审批（随机 id、会话、完整命令、原因、创建时间、5 分钟有效、最多 64 条）→ owner 在 `/web` 批准 → 同一命令 + `Confirm=true` 重试 → 一次性消费；拒绝即删除。校验「同一命令」用精确字符串相等。

### 5.7 会话与认领

- HTTP 会话取 `mcp-session-id`；无该头或 stdio 模式为 `"stateless"`。
- 认领：会话写过的路径集合；其他会话写路径 p 时，若任一已认领路径 q 满足 p 是 q 的祖先或后代（含相等），拒绝。比较用 `resolve_real()`。
- 会话闲置 2 小时清理，运行中任务与执行所属会话不清理。

### 5.8 认证（OAuth 2.1）

- 远程模式启用 SDK 的授权服务器：`AuthSettings(issuer_url=公网地址, resource_server_url=公网地址/mcp, required_scopes=["gemini-win-bridge"], validate_token_resource=False)`，开放动态客户端注册（scope 仅 `gemini-win-bridge`）。
- 客户端注册持久化到配置目录 `clients.json`（重启不丢）；授权码与 access/refresh token 仅在内存——服务重启后 Gemini 需重新授权一次（已知限制）。
- `authorize()` 重定向到 `/web/authorize?...`，owner 粘贴口令 → 校验通过 → 生成授权码 → 跳回客户端 `redirect_uri`。
- 口令：`password` 命令生成或设置，存 `auth.json` 的 `ownerToken`；首次运行向导自动生成并展示。

### 5.9 审计页

- `/web/login`：owner 口令换 HMAC 签名 cookie；失败限流（同一来源 5 次失败后锁定 60 秒）。
- `/web`：待审批（批准/拒绝）、运行中任务（终止）、最近活动；表单带 CSRF token。
- `/web/authorize`：OAuth 授权页（同口令）。
- `/healthz`：仅返回状态；远程模式不返回 workspace。
- 全部页面服务端渲染，无外部资源，文案走 i18n。

### 5.10 连接与隧道

| 模式 | 监听 | 公网地址来源 |
|---|---|---|
| local | 127.0.0.1 | 无，无 OAuth |
| tailscale | 127.0.0.1 | 执行 `tailscale funnel --bg --yes <port>`，DNSName 取自 `tailscale status --json` → `https://<DNSName>/mcp` |
| cloudflare | 127.0.0.1 | 启动 `cloudflared tunnel --url http://127.0.0.1:<port>`，解析输出中的 `https://*.trycloudflare.com` → `/mcp` |
| public | 0.0.0.0 | `publicBaseUrl`（必填、https） |

- 缺失二进制：报错 + winget 安装命令，不自动安装。
- 端口占用：从 `listenPort` 起向上尝试最多 10 个端口，选中后打印并写审计。
- 隧道子进程随服务退出一并终止。
- allowed_hosts：localhost、127.0.0.1、::1 与公网主机名；allowed_origins：本机 http 源、`https://gemini.google.com`、公网源。

### 5.11 CLI、TUI、单实例

- 子命令：`init`、`setup`、`doctor`、`status`、`password`、`url`、`stop`、`config show|path|set`、`serve`、`stdio`；`config set shell=git-bash|powershell|cmd`。
- 无参数 + stdin 为 TTY + 无配置 → TUI 向导；stdin 非 TTY 时不进 TUI，提示用 `init`。
- TUI 捕获启动/运行异常，打印原因并退回 headless 提示，不崩溃。
- 单实例：配置目录下 `server.pid`；探活用 ctypes `OpenProcess(SYNCHRONIZE)` + `WaitForSingleObject(0)`；`serve` 发现存活实例时提示并退出，`stop` 终止该进程及其子进程树。

### 5.12 schema 清洗

对每个工具的 `inputSchema` 递归处理：删除 `title`、`format`、`examples`、`$schema`、`additionalProperties`；`$ref`/`$defs` 内联；`anyOf`/`oneOf` 仅含一个非 null 分支时取该分支，含 null 时删除 null 分支并把字段标为非必填；保留 `type`、`description`、`enum`、`default`、`items`、`properties`、`required`。

## 6. 测试策略

- pytest，全部在 Windows 上运行；CI `windows-latest`。
- 第 4 章 W-01～W-14 每项至少一个测试文件覆盖其验收方法。
- 安全拦截：表驱动用例，每类危险命令 3 种变形（直写、管道拼接、变量展开），另含合法命令白名单（`npm test`、`git status`、`python -m pytest`）。
- 文件层：CRLF、BOM、中文、GBK 四类文件编辑后逐字节比对。
- Code Mode：AST 放行/拒绝用例、`print(6*7)` 行号冒烟、64 次调用上限、取消不崩溃。
- 审计页：用 Starlette `TestClient` 走登录、批准、拒绝、限流。
- 冒烟：`--help`、stdio 握手、Code Mode。

## 7. 打包与发布

- PyInstaller 单文件，manifest `longPathAware`；hiddenimports 覆盖 `mcp`、`textual`、`uvicorn`、`starlette`、`pydantic`。
- 冻结模式工作进程：重执行自身 `gemini-win-bridge.exe --code-mode-worker`。
- CI：pytest → PyInstaller → 冒烟 → 上传 artifact；Release 产物 `windows-x86_64`。
- README 中英双语：安装、配置、连接器注册、隧道选择、常用命令、故障排查、卸载。

## 8. 已知限制（随交付物输出）

- access token 不持久化，服务重启后 Gemini 需重新授权。
- stdio 模式下危险命令不可用。
- 只读文件不可覆盖写。
- 危险命令拦截无法穷举所有变形，以测试用例为准。
- 同一 hostname 只能挂一个 Gemini 连接器（Google 侧约束）。
- trycloudflare 地址每次重启变化。
- 端口自动切换后不会回写 `config.json`，仅打印提示。

## 9. 交付物

1. 仓库（源码、测试、CI、打包配置、双语 README）。
2. GitHub Release `windows-x86_64` 单文件 `.exe`。
3. 用户手册（随 README）。
4. 任务书第 4 章逐项完成情况对照表。
5. 已知限制清单（第 8 节）。
