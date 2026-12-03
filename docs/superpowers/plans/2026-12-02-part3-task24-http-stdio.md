# gemini-win-bridge 实施计划 · 第 3 部分 · Task 24：HTTP/stdio 应用与本地 `serve`

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Task 20 的 `Server` 接到 MCP Streamable HTTP（本地模式，无 OAuth）与 stdio 传输上，实现 `gwb serve`（本地）与 `gwb stdio` 的完整生命周期：单实例检查 → 选端口 → 写 pid → 启动 uvicorn → 退出清理。

**Spec:** 设计文档 §5.11；任务书 §2.9、§3.6、W-04、W-05、W-06、W-09。

**SDK 事实（mcp 2.3.0，已核对）：**
- `Server.streamable_http_app(*, streamable_http_path="/mcp", json_response=False, stateless_http=False, max_request_body_size=4194304, session_idle_timeout=1800, transport_security=None, host="127.0.0.1", auth=None, token_verifier=None, auth_server_provider=None, custom_starlette_routes=None, debug=False) -> Starlette`
- `host` 为 `127.0.0.1`/`localhost`/`::1` 且 `transport_security is None` 时 SDK 自动开启 DNS 重绑定保护（允许 `127.0.0.1:*` 等）；其他 host 必须显式传 `TransportSecuritySettings(allowed_hosts=[...], allowed_origins=[...])`
- `Server.run(read_stream, write_stream, initialization_options, raise_exceptions=False)`；`Server.create_initialization_options()`；`mcp.server.stdio.stdio_server()`
- `mcp.client.streamable_http.streamable_http_client(url, *, http_client: httpx2.AsyncClient | None = None, ...)`（2.x 依赖 `httpx2`，含 `httpx2.ASGITransport`）

**Files:** Create `src/gwb/server/http_app.py`, `src/gwb/server/stdio_app.py`, `tests/test_http_app.py`, `tests/test_serve_e2e.py`; Modify `src/gwb/cli.py`（`cmd_serve`/`cmd_stdio`）, `src/gwb/context.py`（`make_context`）, `pyproject.toml`（dev 依赖 `httpx2`；并把 `uvicorn` 从传递依赖转为直接依赖）

### 接口：`src/gwb/context.py` 追加

- `make_context(cfg: Config, *, dangerous_ok: bool = True, public_url: str | None = None) -> AppContext`：`PathGuard(cfg.workspace, sensitive_paths(cfg.config_dir()))`、`SessionStore(SESSION_IDLE_S)`、`AuditLog(AUDIT_MAX)`、`Approvals()`、`lang=cfg.language`、`dangerous_ok`、`web_base=f"http://127.0.0.1:{cfg.listen_port}/web"`、`public_url`；`executions` 由 Task 22 的 `attach_codemode(ctx)` 注入

### 接口：`src/gwb/server/http_app.py`

- `pick_port(cfg: Config, attempts: int = 10) -> int`：从 `cfg.listen_port` 起依次尝试 `attempts` 个端口，在 `cfg.bind_host()` 上 `bind` 后立即关闭；全失败 → `ConfigError(t("serve.all_ports_busy"))`。Windows 上 socket 设 `SO_EXCLUSIVEADDRUSE`（有此常量时）
- `allowed_hosts_for(cfg: Config, hostnames: list[str]) -> TransportSecuritySettings | None`：`cfg.bind_host()` 为回环且 `hostnames` 为空 → `None`（交给 SDK 自动保护）；否则 `TransportSecuritySettings(allowed_hosts=[f"{h}:*" for h in hostnames] + ["127.0.0.1:*", "localhost:*"], allowed_origins=[f"https://{h}" for h in hostnames] + ["http://127.0.0.1:*", "http://localhost:*", "https://gemini.google.com"])`（任务书 §2.7 允许列表；SDK 的 Host 匹配支持 `host:*` 通配端口形式，实现时以 `mcp.server.transport_security` 的匹配函数与官方文档为准，单测覆盖）
- `health_endpoint(ctx: AppContext) -> Callable`：`GET /healthz` → `JSONResponse({"ok": True, "version": version(), "connect": cfg.connect, "workspace": cfg.connect == "local" and workspace or None})`（远程模式不泄露工作区）
- `build_http_app(ctx: AppContext, cfg: Config, *, issuer_url: str | None = None, token_verifier=None, provider=None, hostnames: list[str] | None = None, extra_routes: list | None = None) -> Starlette`：
  1. `server, _ = build_server(ctx)`
  2. `routes = [Route("/healthz", health, methods=["GET"])] + (extra_routes or [])`
  3. `auth = AuthSettings(issuer_url=issuer_url, resource_server_url=public_url, required_scopes=None) if token_verifier else None`（Task 26 传入）
  4. `server.streamable_http_app(host=cfg.bind_host(), transport_security=allowed_hosts_for(cfg, hostnames or []), auth=auth, token_verifier=token_verifier, auth_server_provider=provider, custom_starlette_routes=routes, session_idle_timeout=1800)`
- `async def serve_http(app: Starlette, cfg: Config, port: int, on_listening: Callable[[int], None]) -> None`：`uvicorn.Config(app, host=cfg.bind_host(), port=port, log_level="warning", access_log=False)`；`uvicorn.Server(config)` 在线程中 `serve()`；主线程每 50 ms 轮询 `server.started`（上限 10 s，超时抛 `RuntimeError`）→ `on_listening(port)`；`try: thread.join() except KeyboardInterrupt: server.should_exit = True; thread.join(5)`

### 接口：`src/gwb/server/stdio_app.py`

- `async def run_stdio_async(ctx: AppContext) -> None`：`server, _ = build_server(ctx)`；`async with stdio_server() as (r, w): await server.run(r, w, server.create_initialization_options(), raise_exceptions=False)`
- `run_stdio(ctx) -> None`：`anyio.run`/`asyncio.run(run_stdio_async)`；stdout 只允许 SDK 输出（不得 `print`），诊断信息一律 stderr；启动前 `sys.stdout.reconfigure(encoding="utf-8")`、`sys.stderr.reconfigure(encoding="utf-8")`

### CLI：`cmd_serve`（本地部分）、`cmd_stdio`

`cmd_serve(args)`：`asyncio.run(_serve_async(args))`，下列步骤写在 `_serve_async` 中：

1. `cfg` 不存在 → 打印 `cli.no_config` 与 `gwb init` 用法，返回 1
2. 单实例（W-09）：`info = read_pid(cfg.config_dir()/"server.pid")`；`info` 存在且 `is_pid_alive(info["pid"])` → 打印 `cli.already_running`（含 pid、端口与 `gwb stop` 提示），返回 1
3. `ctx = make_context(cfg)`；`port = pick_port(cfg)`；`port != cfg.listen_port` → stderr 提示 `serve.port_taken`
4. （Task 27：`tunnel = await start_tunnel(cfg, port)`，得到 `public_url`；失败 → 打印原因与修复提示，返回 1）
5. `write_pid(..., {"pid": os.getpid(), "port": port, "connect": cfg.connect, "public_url": public_url, "started": time.time()})`
6. `app = build_http_app(ctx, cfg, extra_routes=web_routes(ctx, cfg))`（Task 25 注入；本任务先 `None`）
7. 打印横幅（stderr）：MCP 本地地址 `http://127.0.0.1:{port}/mcp`、`/web` 审批页地址、`public_url`（有则打印）、停止方式 `Ctrl+C` 或 `gwb stop`
8. `await serve_http(app, cfg, port, on_listening)`：`on_listening` 在真实 uvicorn 就绪后由后台线程打印 `serve.listening`（stdout，一行 JSON `{"port":..., "url":...}` 便于脚本解析）
9. `finally`：`clear_pid`；`ctx.sessions` 中所有任务 `kill`（Task 11/19 的 `terminate_all(ctx)`）；`ctx.executions` 非空则 `shutdown()`（Task 24 在 ExecutionManager 上新增 `shutdown()`：取消所有运行中的 execution 并等待收尾）；（Task 27）`tunnel.stop()`

`cmd_stdio(args)`：`cfg` 不存在 → stderr 提示后返回 1；`ctx = make_context(cfg, dangerous_ok=False)`；`run_stdio(ctx)`；返回 0

**端口占用口径：** 任务书 W-10 要求「被占用时自动换端口」。`server_info` 的 `local_url` 用实际端口（`serve` 时把实际端口写回 `ctx`：`AppContext` 增加 `port: int | None = None` 字段，`server_info` 优先用它）。

### 测试场景：`tests/test_http_app.py`（进程内，不占真实端口）

fixture `client`（async）：`cfg = Config(workspace=[ws])`，`ctx = make_context(cfg)`，`app = build_http_app(ctx, cfg)`；`async with app.router.lifespan_context(app):` 包住整个用例（SDK 的 `session_manager.run()` 靠 lifespan 启动，`ASGITransport` 不会自动跑）；`httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1")`；`streamable_http_client("http://127.0.0.1/mcp", http_client=hc)` → `ClientSession`。

- [ ] `initialize` 成功；`res.instructions` 含工作区路径与「绝对路径」提示
- [ ] `list_tools` 返回 12 个工具；任一 `inputSchema` 的 `json.dumps` 不含 `"title"`、`"anyOf"`、`"$ref"`
- [ ] `call_tool("server_info", {})` → `is_error` 假，文本含 `connect`
- [ ] `call_tool("write_file", {"Path": "C:/outside.txt", "Content": "x"})` → `is_error` 真
- [ ] `call_tool("read_file", {"Path": str(ws/"a.txt")})`（预写两行）→ 文本以 `1\t` 开头
- [ ] 调用后 `ctx.audit.recent()[-1]["session"]` 非空且不等于 `"stateless"`（SDK 在 `initialize` 响应头下发 `Mcp-Session-Id`，客户端后续请求自动带上）
- [ ] `GET /healthz` → 200，`json()["connect"] == "local"`，`workspace` 列表非空；`Config(connect="tailscale")` 时 `workspace` 为 `None`
- [ ] `GET /mcp` 无 `Accept` 头 → 4xx（SDK 行为，不强求具体码）
- [ ] `pick_port`：占住 `cfg.listen_port` 后返回 `listen_port + 1`；全部占住（10 个）→ `ConfigError`
- [ ] `allowed_hosts_for(cfg_local, []) is None`；`cfg.bind_host()=="0.0.0.0"`、`hostnames=["x.ts.net"]` → `allowed_hosts` 含 `x.ts.net`，`allowed_origins` 含 `https://x.ts.net`
- [ ] DNS 重绑定保护：`httpx2` 请求带 `Host: evil.example` → 4xx（本地模式）

### 测试场景：`tests/test_serve_e2e.py`（真实进程，W-04 / W-09）

- [ ] `test_serve_lifecycle`：`tmp` 配置目录写 `config.json`（`connect=local`，`listenPort` 为 `pick_port` 选出的空闲端口）；`Popen([sys.executable, "-m", "gwb", "serve"], env={..., "GWB_CONFIG_DIR": tmp}, stdout=PIPE, stderr=PIPE, text=True)`；轮询 `server.pid` 出现且 `is_pid_alive`（上限 15 s）；用真实 `streamable_http_client("http://127.0.0.1:{port}/mcp")` 连接：`initialize`、`list_tools` 12 个、`call_tool("server_info")` 成功；随后 `main(["stop"])` → 返回 0；`Popen.wait(10)` 退出；pid 文件已删；端口可重新 `bind`
- [ ] `test_second_instance_exits`：服务运行中再 `Popen` 第二个 `serve` → 15 s 内退出且 stderr 含 `already running`（或 `cli.already_running` 的英文文案）；第一个仍在运行；最后 `stop`
- [ ] `test_stdio_roundtrip`（W-05）：`Popen([sys.executable, "-m", "gwb", "stdio"], env=...)`，stdin/stdout 二进制管道；写一行 `initialize` JSON-RPC（`"params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}`）→ 读到一行含 `"serverInfo"` 的响应且 `serverInfo.name == "gemini-win-bridge"`；写 `notifications/initialized`；写 `tools/list` → 一行含 `"read_file"`；写 `tools/call` `run_command` `{"CommandLine": "cmd /c del /s /q C:\\x", "toolSummary": "t"}` → 响应 `isError` 为真且文本含「stdio」（W-06：危险命令在 stdio 永不可用；`del /q` 无 `/s` 属安全形态不会被拦）；关闭 stdin → 进程 10 s 内退出
- [ ] `test_stdio_stdout_is_json_only`：`asyncio.run` 内用 `anyio.create_memory_object_stream` 造两对流，`monkeypatch.setattr("gwb.server.stdio_app.stdio_server", ...)` 使其 `async with` 产出这两对流（stdin 侧预放 `initialize` 请求）；运行 `run_stdio_async(ctx)`；断言 stdout 流读到的每条消息都是 `JSONRPCMessage`（`jsonrpc_message_adapter`/`pydantic` 校验通过），且没有任何 `print` 文本混入

**验收：** `uv run pytest tests/test_http_app.py tests/test_serve_e2e.py -q` 全绿；手工：`gwb serve` 后浏览器打开 `http://127.0.0.1:7676/healthz` 显示 JSON。提交 `feat: Streamable HTTP and stdio transports with local serve lifecycle`。
