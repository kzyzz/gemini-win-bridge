# gemini-win-bridge 实施计划 · 第 3 部分 · Task 27：隧道（Tailscale Funnel / Cloudflare trycloudflare）与 `serve` 完整生命周期

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `gwb serve` 在 tailscale / cloudflare 模式自动拉起隧道并把公网地址交给 OAuth 与横幅；退出时清理；二进制缺失只报错并给 `winget` 提示，**不自动安装**。

**Spec:** 任务书 §2.7、§2.9、W-10；设计文档 §5.11。

**Files:** Create `src/gwb/tunnels/__init__.py`（空）, `src/gwb/tunnels/base.py`, `src/gwb/tunnels/tailscale.py`, `src/gwb/tunnels/cloudflare.py`, `src/gwb/tunnels/manager.py`, `tests/test_tunnels.py`; Modify `src/gwb/cli.py`（`cmd_serve` 第 4 步与 `finally`）

### 接口：`src/gwb/tunnels/base.py`

- `class TunnelError(Exception)`：`message`（已翻译文案）与 `hint`（修复命令或空）
- `class Tunnel(Protocol)`：`url: str`（公网 MCP 地址，含 `/mcp`）、`hostname: str`；`stop() -> None`
- `resolve_binary(name: str) -> str | None`：`shutil.which(name)`；返回的绝对路径直接交给 `subprocess`（Windows 下可能是 `.cmd`/`.exe`，不要让 `subprocess` 再按 PATHEXT 搜索）
- `run_tool(path: str, args: list[str], timeout: float = 30) -> subprocess.CompletedProcess`：`subprocess.run([path, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)`；超时 → `TunnelError(t("serve.tunnel_timeout"))`
- `hostname_of(url: str) -> str`：`urllib.parse.urlsplit(url).hostname`

### 接口：`src/gwb/tunnels/tailscale.py`

- `FUNNEL_HINT = "winget install Tailscale.Tailscale"`（文案走 `doctor.tailscale_missing`）
- `dns_name(path: str) -> str`：`run_tool(path, ["status", "--json"])` → `json.loads(stdout)` → `Self.DNSName`（去掉末尾 `.`）；非 0 退出或无 `DNSName` → `TunnelError(t("serve.tailscale_not_ready"), hint="tailscale up")`；输出不是 JSON → 同上
- `funnel_off(path: str) -> None`：`run_tool(path, ["funnel", "off"], timeout=15)`，任何失败只 `logging.debug`
- `class TailscaleTunnel`：`__init__(path, hostname)`；`url = f"https://{hostname}/mcp"`；`hostname`；`stop()` → `funnel_off(path)`
- `async start_tailscale(port: int) -> TailscaleTunnel`：
  1. `path = resolve_binary("tailscale")`，None → `TunnelError(t("doctor.tailscale_missing"), hint=FUNNEL_HINT)`
  2. `hostname = dns_name(path)`
  3. 先 `funnel_off(path)` 清掉上次残留（设计：stale funnel off then re-open），再 `run_tool(path, ["funnel", "--bg", "--yes", str(port)], timeout=60)`；非 0 → `TunnelError(t("serve.funnel_failed", stderr 末 3 行), hint="tailscale funnel status / 在管理后台开启 Funnel 与 HTTPS 证书")`
  4. 返回 `TailscaleTunnel(path, hostname)`
- 这几个函数同步（`subprocess.run`）；在 `asyncio.to_thread` 中调用

### 接口：`src/gwb/tunnels/cloudflare.py`

- `CLOUDFLARED_HINT = "winget install Cloudflare.cloudflared"`
- `URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)`
- `class CloudflareTunnel`：`__init__(proc, url)`；`hostname`；`stop()`：`terminate_tree(proc, can_signal=False)`（Task 12）
- `async start_cloudflare(port: int) -> CloudflareTunnel`：
  1. `path = resolve_binary("cloudflared")`，None → `TunnelError(t("doctor.cloudflare_missing"), hint=CLOUDFLARED_HINT)`
  2. `proc = subprocess.Popen([path, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"], stdout=PIPE, stderr=STDOUT, text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)`
  3. 后台线程逐行读 `proc.stdout`，每行追加到 `deque(maxlen=200)`，命中 `URL_RE` 即记 `url`；进程在读到 URL 前退出 → 置 `failed` 并保存最后 10 行
  4. 轮询（`await asyncio.sleep(0.2)`，上限 30 s）：出现 URL → `CloudflareTunnel(proc, url + "/mcp")`；进程退出 → `TunnelError(t("serve.cloudflare_failed", 尾部日志), hint=CLOUDFLARED_HINT)`；超时 → `terminate_tree` 并 `TunnelError(t("serve.tunnel_timeout"))`
- 构造 `hostname` 属性 = `hostname_of(url)`

### 接口：`src/gwb/tunnels/manager.py`

- `async start_tunnel(cfg: Config, port: int) -> Tunnel | None`：`local` → None；`public` → `_StaticTunnel(cfg.public_base_url + "/mcp")`（`stop()` 空操作）；`tailscale` → `start_tailscale(port)`；`cloudflare` → `start_cloudflare(port)`
- `funnel_off_for(cfg: Config) -> None`：`cfg.connect == "tailscale"` 且 `resolve_binary("tailscale")` 存在 → `tailscale.funnel_off(path)`（`gwb stop` 兜底用；Task 23 的临时 `subprocess.run` 换成它）

### 接入：`cli.cmd_serve`

把 Task 24 的第 4 步与 `finally` 改为：

```
4. tunnel = None
   try: tunnel = await start_tunnel(cfg, port)
   except TunnelError as e: 打印 e.message 与 hint，返回 1（pid 文件尚未写，无需清理）
   public_url = tunnel.url if tunnel else None
   hostname = tunnel.hostname if tunnel else None
   远程模式：provider = BridgeProvider(cfg.config_dir()/"clients.json"); provider.set_issuer(public_url)
6. build_http_app(ctx, cfg, issuer_url=public_url, provider=provider 或 None, hostnames=[hostname] if hostname else [], extra_routes=web_routes(...) + (oauth_routes(...) if provider else []))
7. 横幅：本地地址、/web、public_url（粗体一行）、cloudflare 模式追加 t("serve.tunnel_url")（「地址每次重启都会变，请同步更新 Gemini 连接器」）、远程模式追加 t("serve.hostname_binding")（「Google 按 hostname 绑定连接器，同一 hostname 只挂一个」）、OAuth 提示：粘贴 `public_url` 到 Gemini，Client ID/Secret 留空，授权页输入 owner 口令
finally: clear_pid → terminate_all → executions.shutdown → tunnel.stop()（tunnel 非 None；异常只记日志）
```

`cmd_serve` 因有 `await`：`cmd_serve` 内部用 `asyncio.run(_serve_async(args))`，`serve_http` 内部自己起线程，不与事件循环冲突。隧道启动放在 `asyncio.to_thread`。

**i18n 补充键：** `serve.tailscale_not_ready serve.funnel_failed serve.cloudflare_failed serve.tunnel_timeout serve.oauth_steps`

### 测试场景：`tests/test_tunnels.py`（用假二进制，CI 无真实隧道）

fixture `fake_bin(tmp_path)`：写 `fake_tailscale.py` 与 `tailscale.cmd`（`@"%~dp0\..\py\python.exe" "%~dp0\fake_tailscale.py" %*`，其中解释器用 `sys.executable` 的绝对路径写入）、`fake_cloudflared.py` 与 `cloudflared.cmd`；`monkeypatch.setenv("PATH", str(fake_dir) + os.pathsep + os.environ["SystemRoot"] + r"\System32")`。假脚本按子命令分派并写日志 `calls.txt`：
- `tailscale status --json`：环境变量 `FAKE_TS_LOGGED_OUT=1` 时退出 1 + stderr `not running`；否则输出 `{"Self": {"DNSName": "box.tail1234.ts.net."}, "BackendState": "Running"}`
- `tailscale funnel off`：记录；`FAKE_TS_FUNNEL_FAIL=1` 时退出 1
- `tailscale funnel --bg --yes <port>`：记录，退出 0
- `cloudflared tunnel --url <url> --no-autoupdate`：stderr 打印两行噪音后第 3 行 `| https://abc-def.trycloudflare.com |`，随后 `time.sleep(600)`；`FAKE_CF_FAIL=1` 时 stderr 打印错误并退出 1

- [ ] `start_tunnel(Config(connect="local"), 7676)` 为 None；`Config(connect="public", public_base_url="https://x.example")` → `url == "https://x.example/mcp"`，`stop()` 不报错
- [ ] tailscale：`await start_tailscale(7676)` → `url == "https://box.tail1234.ts.net/mcp"`，`hostname == "box.tail1234.ts.net"`；`calls.txt` 中命令顺序为 `status --json` → `funnel off` → `funnel --bg --yes 7676`；`tunnel.stop()` 后末尾多一条 `funnel off`
- [ ] tailscale 未登录：`FAKE_TS_LOGGED_OUT=1` → `TunnelError`，`hint` 含 `tailscale up`
- [ ] tailscale funnel 失败：`FAKE_TS_FUNNEL_FAIL=1` → `TunnelError`，`message` 含 `funnel`，`hint` 非空
- [ ] tailscale 缺失：PATH 只留 System32 → `TunnelError`，`hint == "winget install Tailscale.Tailscale"`
- [ ] cloudflare：`await start_cloudflare(7676)` → `url == "https://abc-def.trycloudflare.com/mcp"`；`hostname`；`tunnel.stop()` 后 `proc.poll() is not None` 且 `is_pid_alive(proc.pid)` 为假（5 s 内）
- [ ] cloudflare 提前退出：`FAKE_CF_FAIL=1` → `TunnelError`，`message` 含假脚本输出的错误文本
- [ ] cloudflare 缺失 → `hint == "winget install Cloudflare.cloudflared"`
- [ ] `hostname_of("https://a.b.ts.net/mcp") == "a.b.ts.net"`
- [ ] `funnel_off_for(Config(connect="tailscale"))` 在假二进制下写入一条 `funnel off`；`connect="local"` 时不调用任何命令

**手工验收（W-10，记入 Task 30 的清单）：** 真机 `tailscale` 与 `cloudflared` 两种模式各完整走通一次「注册 → 授权 → 调用 → 重启后地址更新」。

**验收：** `uv run pytest tests/test_tunnels.py -q` 全绿；`uv run pytest -q` 全量不回归。提交 `feat: Tailscale Funnel and Cloudflare quick tunnels`。
