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
│  ├─ file_tools.py       # read_file / write_file / edit_file / list_dir
│  ├─ search_tools.py     # grep_search / find_by_name
│  ├─ command_tools.py    # run_command / manage_task
│  ├─ codemode_tools.py   # execute / poll_execution / cancel_execution
│  └─ info_tools.py       # server_info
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

### 5.0 限制值总表（实现与测试以此为准，不得放宽）

| 范围 | 限制 | 值 |
|---|---|---|
| read_file | 单次返回 | ≤800 行且 ≤46080 字节 |
| read_file | 单文件上限 | 100 MB |
| read_file | 二进制判定 | 前 8192 字节含 NUL |
| read_file | 内联图片 | PNG/JPEG/GIF/WebP，≤5 MB，校验 magic number |
| list_dir | 条目 | 500 |
| grep_search | 命中 / 单文件 / 行内容 | 100 / 10 MB / 240 字符 |
| find_by_name | 命中 | 100 |
| run_command | `WaitMsBeforeAsync` | 500–10000 ms（越界则夹到边界） |
| run_command / manage_task status | 挂起等待 | `holdMs`，默认 45000，范围 500–55000 |
| run_command | 输出上限 | 10240 字节，超出截断并标注 |
| 任务 | 每会话保留已完成 | 20 |
| 活动日志 | 条数 | 200 |
| 审计 | 条数 / 参数截断 / 输出截断 | 200 / 500 / 1500 字符 |
| Code Mode | 单片段工具调用 | 64 |
| Code Mode | 同时运行 | 6 |
| Code Mode | 单次执行最长 | 120 秒 |
| Code Mode | 保留已完成 | 32 |
| Code Mode | 执行日志 | 200 条，每条 2000 字符 |
| Code Mode | 单次执行累积输出 | 10 MB（日志 + 返回值共享，超出则终止） |
| 审批 | 有效期 / 同时待审批 | 5 分钟 / 64 |
| 会话 | 闲置清理 | 2 小时 |
| 命令解析 | 递归深度 / 花括号展开 | 4 层 / 64 |
| 配置 | 端口 | 1–65535，默认 7676；占用时向上最多试 10 个 |

### 5.1 Code Mode 的工具回调（方案 A）

子进程与主服务之间走 stdin/stdout 的 JSON 行协议：子进程内 `tools.<name>(args)` 向主服务发请求，主服务在**同一 dispatcher** 中以发起会话的身份执行，因此认领、白名单、黑名单、审计全部复用。子进程环境只有 `PATH` 与 `PYTHONIOENCODING=utf-8`。

**通道纪律**：子进程的 stdout 只走协议，由 worker 直接写原始 fd 1；片段代码看不到这个 fd。worker 启动时把 `sys.stdout` 替换为一个只写 stderr 的文本流，`print` 重绑定为该流上的打印；traceback 与子进程自身诊断同样写 stderr。主服务把 stderr 按行读入执行日志（200 条 × 2000 字符）。**10 MB 是单次执行的单一共享预算**：主服务为该执行累积的字节数（截断后的日志行 + 片段返回值的序列化文本）之和达到 10 MB 时，终止该执行并以「输出超出上限」为结果，不继续累积。不存在第二个 10 MB 上限。

否决方案 B（子进程作为 MCP 客户端连回本服务）：stdio 模式不可用、需绕 OAuth、会话归属混乱。

### 5.2 Code Mode 防护（两层）

- **片段命名空间**（由 worker 预注入，片段里没有 `import`，拿不到其他名字）：`tools`（工具代理）、`json`（标准库 `json` 模块，仅片段命名空间可见）、`print`（写日志通道，见 5.1）、裁剪后的 `__builtins__`。
- **AST 放行规则**（写入测试）：允许 `await tools.<工具名>({字面量})`、对 `tools`/`json`/字面量的调用、`return`、`if/for/while/try`、推导式、普通赋值与表达式；禁止 `import`、任何以 `__` 开头的名字或属性、下划线开头的属性访问、对 `json` 的属性访问仅限 `loads`/`dumps`、对 `tools` 的属性访问仅限已注册的工具名、对其他对象的属性访问仅限 str/list/dict/set/tuple/int/float/bytes 的公开方法。违反即拒绝，不启动子进程。
- **名字规则**：`Name` 处于读取位置时，当且仅当它是片段内先赋值的局部变量、预注入命名空间（`tools`/`json`/`print`）、或 builtins 白名单成员才放行；其余一律拒绝。因此 `open/eval/exec/compile/__import__/globals/locals/getattr/setattr/vars/input/breakpoint/help` 不需要单独列黑名单——不在白名单即被拒。
- **builtins 白名单**（与名字规则一一对应，worker 注入的 `__builtins__` 恰为下列名字，测试逐一断言存在）：`abs`、`all`、`any`、`ascii`、`bin`、`bool`、`bytes`、`callable`、`chr`、`dict`、`divmod`、`enumerate`、`filter`、`float`、`format`、`frozenset`、`hex`、`int`、`isinstance`、`issubclass`、`iter`、`len`、`list`、`map`、`max`、`min`、`next`、`oct`、`ord`、`pow`、`range`、`repr`、`reversed`、`round`、`set`、`slice`、`sorted`、`str`、`sum`、`tuple`、`type`、`zip`。明确不在其中：`open`、`input`、`exec`、`eval`、`compile`、`__import__`、`globals`、`locals`、`vars`、`getattr`、`setattr`、`delattr`、`hasattr`、`breakpoint`、`help`、`exit`、`quit`、`memoryview`、`object`、`super`、`classmethod`、`staticmethod`、`property`、`print`（`print` 在片段命名空间里，不在 builtins 中）。

### 5.3 进程创建、等待与终止（W-01/W-02/W-03）

**创建**
- 普通命令：`[shell, "-c", cmd]`，`creationflags=CREATE_NEW_PROCESS_GROUP`（与父进程共享控制台，可向进程组发 CTRL_BREAK 优雅终止）。
- 守护进程（`IsDaemon=true`）：`CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`（无控制台、独立于父进程会话，父进程退出时不被连带关闭）。

**等待时序（run_command）**
1. `WaitMsBeforeAsync` 夹到 500–10000。
2. 启动进程，合并捕获 stdout/stderr。
3. `IsDaemon=true`：不等待，立即返回 task id。
4. 否则等待至 `WaitMsBeforeAsync`；已结束 → 返回完整输出（截断至 10240 字节）；未结束 → 后台化并返回 task id，提示用 `manage_task` 跟进。
5. `manage_task status`：若任务未结束再等待至 `holdMs`，结束则返回输出，否则仍返回运行中。

**终止顺序**
1. 仅当进程带控制台（非守护进程且 `serve` 自身有控制台）时尝试向进程组发 CTRL_BREAK；发送失败或已 detached 时不抛错、**不等待**，直接进入下一步。
2. 发送成功则等待 3 秒；仍存活进入下一步。
3. 整树终止分两步配合：趁根进程存活先 `taskkill /PID <pid> /T /F` 清掉 Windows 父子链内的原生子树，再 `TerminateJobObject` 兜底——启动时每个任务进程即挂入独立 Job Object（ctypes，纯标量参数、无结构体，PyInstaller 无风险）。引入 Job Object 的原因：MSYS fork/exec 出的孙进程不在 Windows 进程树内、`taskkill /T` 够不到，只能靠 Job 整树覆盖；反之经 shell broker（如 PowerShell `Start-Process`）启动的孙进程不在 Job 内、且根进程死后 taskkill 也够不到，故 taskkill 必须先行。无 job 句柄时仅 taskkill。
4. 仍存活则对进程自身 `kill()` 作最后兜底。
5. 终止后记录退出状态为「已终止」而非正常退出码。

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
- **内层命令按目标 shell 再解析**：POSIX 解析器剥离出 `powershell -Command "<inner>"` 后，`<inner>` 交给 PowerShell 解析器做完整解析（分隔符、变量、转义按 PowerShell 规则）再走规则表；`cmd /c <inner>` 交给 cmd 解析器。不做仅名字匹配的字符串搜索。内层解析深度计入 4 层上限。
- 规则表 `rules.py`：每条规则 = 命令名匹配 + 参数模式 → 类别 + 原因文案。类别：删除销毁、磁盘分区、电源、git 危险操作（含环境变量与配置键注入）、`find -exec` 族、`xargs`；cmd 补充 `del /s /q`、`rmdir|rd /s /q`、`format`、`shutdown /s`、`reg delete`；PowerShell 补充 `Remove-Item` **及其全部内置别名 `ri`/`rm`/`rmdir`/`rd`/`del`/`erase`** 带 `-Recurse`/`-Force`、`Format-Volume`、`Stop-Computer`、`Restart-Computer`、`Invoke-Expression`/`iex`、`Clear-RecycleBin`、`diskpart`。PowerShell 命令名与参数名匹配大小写不敏感，参数允许缩写（如 `-Rec`、`-Fo`）视同全称。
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
- 端口占用：从 `listenPort` 起向上最多尝试 10 个端口；10 个全占满则报错退出，列出尝试过的端口范围并提示用 `gwb config set listenPort=<n>` 更换。选中非默认端口时打印提示，不回写 `config.json`。
- **隧道生命周期**（两种模式不同）：
  - cloudflare：`cloudflared` 是本服务的子进程，随服务退出（含 `stop`）一并终止。
  - tailscale：`tailscale funnel --bg --yes <port>` 由 `tailscaled` 托管，本服务退出后 funnel 仍在，会留下指向死端口的公网入口。因此：`serve` 正常退出（Ctrl+C、`stop`）时执行 `tailscale funnel off`；`stop` 命令在终止服务进程后自行再执行一次 `tailscale funnel off` 兜底（因为 Windows 下强杀进程不会执行清理逻辑）。进程崩溃或被任务管理器直接结束的，funnel 会残留；下次 `serve` 启动时若 `tailscale funnel status` 显示有存活的 funnel，**先执行 `tailscale funnel off`，再按本次选定的端口重新开启**（不复用旧 funnel，避免旧入口指向其他端口）。
- 公网地址在隧道就绪后才确定（cloudflare 每次不同），因此 `serve` 的启动顺序为：选定端口 → 启动隧道并取得公网地址 → 组装应用（OAuth `issuer_url`/`resource_server_url`/allowed_hosts 以该地址填入）→ 监听。隧道在上游尚未监听的几百毫秒内返回 502，客户端重试即可。
- allowed_hosts：localhost、127.0.0.1、::1 与公网主机名；allowed_origins：本机 http 源、`https://gemini.google.com`、公网源。

### 5.11 CLI、TUI、单实例

- 子命令：`init`、`setup`、`doctor`、`status`、`password`、`url`、`stop`、`config show|path|set`、`serve`、`stdio`；`config set shell=git-bash|powershell|cmd`。
- 无参数 + stdin 为 TTY + 无配置 → TUI 向导；stdin 非 TTY 时不进 TUI，提示用 `init`。
- TUI 捕获启动/运行异常，打印原因并退回 headless 提示，不崩溃。
- 单实例：配置目录下 `server.pid`；探活用 ctypes `OpenProcess(SYNCHRONIZE)` + `WaitForSingleObject(0)`；`serve` 发现存活实例时提示并退出，`stop` 终止该进程及其子进程树。

### 5.12 schema 清洗

对每个工具的 `inputSchema` 递归处理：删除 `title`、`format`、`examples`、`$schema`、`additionalProperties`；`$ref`/`$defs` 内联；`anyOf`/`oneOf` 含 null 分支时删除 null 并把该字段从 `required` 移除，之后恰剩一个分支则取该分支内联；**剩余分支仍多于一个时保留 `anyOf`**，不猜测压缩成某一类型。当前所有工具的参数类型都是单分支（`ArtifactMetadata` 为 object|null），测试对 11 个工具逐一断言清洗后不含 `anyOf`/`oneOf`/`$ref`，若日后新增多分支字段该测试会失败并强制重新决定。

## 6. 测试策略

- pytest，全部在 Windows 上运行；CI `windows-latest`。
- 第 4 章 W-01～W-14 每项至少一个测试文件覆盖其验收方法。
- 安全拦截：表驱动用例，每类危险命令 3 种变形（直写、管道拼接、变量展开），另含合法命令白名单（`npm test`、`git status`、`python -m pytest`）。
- 文件层：CRLF、BOM、中文、GBK 四类文件编辑后逐字节比对。
- Code Mode：AST 放行/拒绝用例、`print(6*7)` 行号冒烟（断言 `42` 出现在执行日志且结果字段可解析）、64 次调用上限、取消不崩溃、协议通道不受片段 `print`/traceback 干扰。
- 进程终止：守护进程（detached，无控制台）kill 后父子进程全部消失，验证 CTRL_BREAK 不适用时直接走 `taskkill`。
- PowerShell 别名与参数缩写：`ri`、`rm -Recurse -Force`、`del -r -fo` 等变形全部被拒绝。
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
- tailscale 模式下进程崩溃或被任务管理器直接结束时，funnel 会残留到下次 `serve` 或手动 `tailscale funnel off`。

## 9. 交付物

1. 仓库（源码、测试、CI、打包配置、双语 README）。
2. GitHub Release `windows-x86_64` 单文件 `.exe`。
3. 用户手册（随 README）。
4. 任务书第 4 章逐项完成情况对照表。
5. 已知限制清单（第 8 节）。
