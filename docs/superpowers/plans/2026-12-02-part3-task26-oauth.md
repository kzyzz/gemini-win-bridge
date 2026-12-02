# gemini-win-bridge 实施计划 · 第 3 部分 · Task 26：OAuth 2.1 授权服务器（远程模式）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 远程模式（tailscale / cloudflare / public）下用 SDK 的授权服务器 + 自定义 provider 完整实现 OAuth 2.1：动态客户端注册（持久化 `clients.json`）、PKCE 强制、owner 口令授权页、授权码换 token、刷新、撤销、bearer 校验。

**Spec:** 设计文档 §5.8、§5.9；任务书 §2.8、§3.6、W-08。

**SDK 事实（mcp 2.3.0，已核对）：**
- `OAuthAuthorizationServerProvider[AuthorizationCodeT, RefreshTokenT, AccessTokenT]` 为 Protocol，需实现：`get_client(client_id)`、`register_client(client_info)`、`authorize(client, params) -> str`、`load_authorization_code(client, code)`、`exchange_authorization_code(client, code) -> OAuthToken`、`load_refresh_token(client, refresh_token)`、`exchange_refresh_token(client, refresh_token, scopes) -> OAuthToken`、`revoke_token(token)`、`load_access_token(token)`
- `AuthorizationCode(code, scopes, expires_at, client_id, code_challenge, redirect_uri, redirect_uri_provided_explicitly, resource, subject)`；`OAuthToken(access_token, token_type="Bearer", expires_in, scope, refresh_token)`；`AccessToken(token, client_id, scopes, expires_at, resource, subject, claims)`；`AuthorizationParams(state, scopes, code_challenge, redirect_uri, redirect_uri_provided_explicitly, resource)`
- `AuthorizeError(AuthorizationErrorCode.INVALID_REQUEST, "...")` → SDK 重定向 `error=invalid_request`；`RegistrationError(RegistrationErrorCode.INVALID_REDIRECT_URI, "...")`
- `ProviderTokenVerifier(provider)` 实现 `TokenVerifier.verify_token`
- `AuthSettings(issuer_url, service_documentation_url, client_registration_options=ClientRegistrationOptions(enabled, valid_scopes, default_scopes, client_secret_expiry_seconds), revocation_options, required_scopes, resource_server_url, validate_token_resource)`
- `Server.streamable_http_app(auth=, token_verifier=, auth_server_provider=)` 自动挂载 `/.well-known/oauth-authorization-server`、`/register`、`/authorize`、`/token`、`/revoke`、`/.well-known/oauth-protected-resource`，未带 token 访问 `/mcp` 返回 401 + `WWW-Authenticate: Bearer resource_metadata=...`
- 客户端侧测试用 `mcp.client.auth.OAuthClientProvider(server_url, client_metadata, storage, redirect_handler, callback_handler)`，`TokenStorage` 需实现 `get_tokens/set_tokens/clear`

**Files:** Create `src/gwb/auth/provider.py`, `src/gwb/auth/verifier.py`, `src/gwb/web/oauth_pages.py`, `tests/test_oauth.py`; Modify `src/gwb/server/http_app.py`（`AuthSettings` 组装）, `src/gwb/cli.py`（远程分支传入 provider）

### 接口：`src/gwb/auth/provider.py`

- `SCOPE = "gemini-win-bridge"`；`CODE_TTL = 600`；`ACCESS_TTL = 3600`；`REFRESH_TTL = 30 * 86400`
- `_new_token() -> str`（`"gwb_" + secrets.token_urlsafe(32)`）
- `class PendingAuthorization`（dataclass）：`id, client_id, redirect_uri, state, scopes, code_challenge, resource, created`
- `class BridgeProvider(OAuthAuthorizationServerProvider[AuthorizationCode, str, AccessToken])`：
  - `__init__(self, clients_path: Path | None = None)`：内存 `_clients: dict[str, OAuthClientInformationFull]`、`_pending: dict[str, PendingAuthorization]`、`_codes: dict[str, AuthorizationCode]`、`_access: dict[str, AccessToken]`、`_refresh: dict[str, tuple[str, list[str], float]]`（refresh_token → (client_id, scopes, expires_at)）；`clients_path` 非空则 `load_clients()`
  - `load_clients()`：读 `{"clients": [...]}`，每项 `OAuthClientInformationFull.model_validate`；文件损坏 → 空列表并 `logging.warning`
  - `save_clients()`：`{"clients": [c.model_dump(mode="json") for c in _clients.values()]}`，`secure_dir` 后 `atomic_write`
  - `async get_client(client_id) -> OAuthClientInformationFull | None`
  - `async register_client(client_info)`：`redirect_uris` 为空 → `RegistrationError(INVALID_REDIRECT_URI, "redirect_uris required")`；scope 解析后不在 `{SCOPE}` 内 → `RegistrationError(INVALID_CLIENT_METADATA, "only scope gemini-win-bridge is allowed")`（`grant_types` 中出现非 `authorization_code`/`refresh_token` 亦拒绝）；保存并落盘
  - `async authorize(client, params) -> str`：`params.code_challenge` 为空 → `AuthorizeError(INVALID_REQUEST, "PKCE required")`；`str(params.redirect_uri)` 不在 `client.redirect_uris` → `AuthorizeError(INVALID_REQUEST, "redirect_uri not registered")`；生成 `PendingAuthorization(id="req_" + token_hex(8), ...)` 存入 `_pending`；返回 `f"{issuer}/web/authorize?req={id}"`（`issuer` 由 `set_issuer(url)` 注入，`serve` 在拿到公网地址后调用）
  - `issue_code(req: PendingAuthorization, now: float | None = None) -> AuthorizationCode`：`AuthorizationCode(code=token_urlsafe(32), scopes=req.scopes, expires_at=now+CODE_TTL, client_id, code_challenge, redirect_uri=AnyUrl(req.redirect_uri), redirect_uri_provided_explicitly=True, resource, subject="owner")`；存 `_codes` 并从 `_pending` 移除
  - `async load_authorization_code(client, code)`：取不到/`client_id` 不符/已过期 → None 并删除
  - `async exchange_authorization_code(client, authorization_code) -> OAuthToken`：从 `_codes` 删除（一次性）；签发 access + refresh；返回 `OAuthToken(access_token, expires_in=ACCESS_TTL, scope=" ".join(scopes), refresh_token)`
  - `async load_refresh_token(client, refresh_token) -> str`：存在、`client_id` 相符、未过期 → 返回原 token，否则 None
  - `async exchange_refresh_token(client, refresh_token, scopes) -> OAuthToken`：`scopes` 为空用旧 scopes；子集校验（超集 → `TokenError(INVALID_SCOPE)`）；撤销旧 refresh 与对应 access，签发新对
  - `async revoke_token(token)`：`AccessToken` → 删 `_access`；`str` → 删 `_refresh` 并删其关联 access
  - `async load_access_token(token) -> AccessToken | None`（过期返回 None）
  - `async load_jwks()`：不需要（无 `client_secret_post`/JWT）；不实现
- **存储策略：** 客户端注册落盘；授权码、pending、access、refresh 仅内存（设计 §5.8：重启后 Gemini 需重新授权一次，已知限制）

### 接口：`src/gwb/auth/verifier.py`

- `class BridgeTokenVerifier`：`__init__(provider)`；`async verify_token(token) -> AccessToken | None` = `provider.load_access_token(token)`（不用 `ProviderTokenVerifier` 也可，二者等价；选一即可）

### 接口：`src/gwb/web/oauth_pages.py`

- `oauth_routes(provider: BridgeProvider, cfg: Config, *, owner_hash: str, throttle: LoginThrottle) -> list[Route]`：

| 路由 | 方法 | 行为 |
|---|---|---|
| `/web/authorize` | GET | `req` 不在 `_pending` → 404 `web.oauth_expired`；否则渲染同意页：客户端名称（`client.client_name or client_id`）、scope、重定向目标主机、`<form method=post>`：`password`、隐藏 `req`、按钮「授权」「拒绝」；响应头同 Task 25 安全头 |
| `/web/authorize` | POST `action=deny` | 取出 pending → 303 `redirect_uri?error=access_denied&state=...` |
| `/web/authorize` | POST（默认） | `owner_hash` 为 None → 403 `web.no_password_yet`；限流 key `f"oauth:{ip}"`（同 5/60 s）；`verify_token` 失败 → 401 `web.login_bad`；成功 → `code = issue_code(req)` → 303 `redirect_uri?code=<code>&state=<state>`（`state` 为 None 时不带该参数） |

**授权页不走登录 cookie、不要 CSRF token**：凭据就是本次输入的口令，且不存在可被跨站利用的已登录状态。

### 接入：`http_app.build_http_app`

- 参数 `issuer_url`/`token_verifier`/`provider` 已在 Task 24 预留。`provider` 非空且 `issuer_url` 非空时：
  ```python
  auth = AuthSettings(
      issuer_url=issuer_url,
      resource_server_url=f"{issuer_url}/mcp",
      required_scopes=[SCOPE],
      validate_token_resource=False,
      client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
  )
  ```
  `token_verifier` 为 None 时用 `BridgeTokenVerifier(provider)`
- 本地模式：三者都为 None → 无鉴权（Task 24 行为不变）

### 接入：`cli.cmd_serve` 远程分支

- `cfg.connect in ("tailscale", "cloudflare", "public")` 且拿到 `public_url`（Task 27 的隧道步骤）：`provider = BridgeProvider(cfg.config_dir()/"clients.json"); provider.set_issuer(public_url)`；`build_http_app(ctx, cfg, issuer_url=public_url, provider=provider, hostnames=[hostname_of(public_url)], extra_routes=web_routes(...) + oauth_routes(...))`；横幅多打印 `public_url`
- `public_url` 必须是 `https://`（`public` 模式 `publicBaseUrl` 非 https → `ConfigError`，在 `config.py` 校验）

### 测试场景：`tests/test_oauth.py`（`TestClient`，`connect="tailscale"`，`issuer="https://box.tail1234.ts.net"`，`app = build_http_app(ctx, cfg, issuer_url=issuer, provider=provider, hostnames=["box.tail1234.ts.net"], extra_routes=oauth_routes(...))`，`with app.router.lifespan_context(app)`，请求头带 `Host: box.tail1234.ts.net`）

- [ ] `GET /mcp` 无 token → 401，`www-authenticate` 含 `resource_metadata="https://box.tail1234.ts.net/.well-known/oauth-protected-resource/mcp"`
- [ ] `GET /.well-known/oauth-protected-resource/mcp` → 200，`authorization_servers[0] == issuer`，`scopes_supported == ["gemini-win-bridge"]`
- [ ] `GET /.well-known/oauth-authorization-server` → 200，`registration_endpoint`、`authorization_endpoint`、`token_endpoint` 均以 issuer 开头，`code_challenge_methods_supported` 含 `S256`，`grant_types_supported` 含 `authorization_code` 与 `refresh_token`
- [ ] `POST /register`（`redirect_uris=["https://client.example/cb"]`, `client_name="t"`, `token_endpoint_auth_method="client_secret_post"`, `grant_types=["authorization_code","refresh_token"]`, `response_types=["code"]`）→ 201 含 `client_id`、`client_secret`；`clients.json` 存在且 `clients[0].client_id` 相符；新建 `BridgeProvider(同路径)` 的 `get_client` 可取到
- [ ] `POST /register` 无 `redirect_uris` → 400 `invalid_redirect_uri`；`scope="admin"` → 400 `invalid_client_metadata`
- [ ] `GET /authorize` 正常参数（`code_challenge` + `S256` + `state=s1` + `resource=issuer/mcp`）→ 302 到 `/web/authorize?req=`；`GET` 该地址 → 200 含 `client.example` 与客户端名
- [ ] `GET /authorize` 无 `code_challenge` → 302 `redirect_uri?error=invalid_request`；`redirect_uri` 未注册 → `error=invalid_request`；`scope=admin` → `error=invalid_scope`
- [ ] `POST /web/authorize` 错口令 → 401；正确口令 → 303 `https://client.example/cb?code=...&state=s1`
- [ ] `POST /token` `grant_type=authorization_code` + `code_verifier`（匹配 challenge）→ 200 含 `access_token`、`refresh_token`、`token_type == "Bearer"`、`expires_in == 3600`；同一 code 重放 → 400 `invalid_grant`；错误 verifier → 400 `invalid_grant`
- [ ] `POST /token` `grant_type=refresh_token` → 200 新 `access_token`；旧 refresh 再用 → 400；旧 access 访问 `/mcp` → 401，新 access → 200
- [ ] `POST /revoke` 当前 refresh → 200；之后 refresh 失败，access 仍可用（直至过期或一并撤销：按实现断言——本计划选择「撤销 refresh 时一并删除其 access」，故 access 也 401）
- [ ] 带有效 token 的 `POST /mcp`（`initialize` JSON）→ 200 且响应体含 `"serverInfo"`；伪造 token → 401
- [ ] 授权过期：`PendingAuthorization` 创建后 `created` 改为 600 s 前 → `GET /web/authorize` → 404
- [ ] **SDK 客户端全流程**（W-08 自动化版）：`http_client=httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url=issuer, headers={"Host": "box.tail1234.ts.net"}, auth=OAuthClientProvider(server_url, client_metadata, InMemoryTokenStorage(), redirect_handler=consent, callback_handler=cb))`，其中 `InMemoryTokenStorage` 实现 `mcp.client.auth.oauth2.TokenStorage`（`get_tokens/set_tokens/clear`）；`consent(url)` 用另一个 `httpx2.AsyncClient(ASGITransport(app))` 对 `url` 发 GET、再 POST 口令；`cb()` 返回 `AuthorizationCodeResult(code, state)`；`streamable_http_client(server_url, http_client=http_client)` → `ClientSession(initialize)` 成功，`list_tools` 12 个；断言 provider 内存中存在 1 条 access token

**i18n 补充键：** `web.oauth_title web.oauth_client web.oauth_scope web.oauth_redirect web.oauth_allow web.oauth_deny web.oauth_expired`

**验收：** `uv run pytest tests/test_oauth.py -q` 全绿。提交 `feat: OAuth 2.1 authorization server with PKCE and owner consent`。
