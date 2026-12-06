# 验收对照表 · gemini-win-bridge

> 本文档对应任务书第 4 章 W-01～W-14 的逐项完成情况、第 6 章的 10 步端到端
> 验收清单与已知限制清单。「证据」列引用仓库内的测试文件与用例名；自动化测试
> 以 `uv run pytest -q` 全绿为准（737+ 通过）；标「待实测」的条目需要真实环境
> 手工验收后回填。

## W-01～W-14 完成情况对照表

| 条目 | 实现位置（模块） | 证据 |
|------|------------------|------|
| W-01 shell 兼容（Git Bash / PowerShell / cmd） | `src/gwb/commands/runner.py`（`resolve_shell`、creationflags） | `tests/test_runner.py::test_git_bash_runs_echo_and_pwd`、`test_powershell_shell_runs_command`、`test_cmd_shell_runs_command`、`test_resolve_shell_git_bash_uses_bash_dash_c` |
| W-02 进程树终止 | `src/gwb/commands/terminate.py` + 每任务独立 Job Object | `tests/test_terminate.py::test_terminate_tree_kills_grandchild_process`、`test_terminate_tree_kills_msys_fork_grandchild`、`test_terminate_tree_kills_daemon_tree`、`test_terminate_tree_graceful_then_kill` |
| W-03 信号层（唯一 signal 入口） | `src/gwb/commands/signals.py`（全仓库唯一 `import signal` 的模块） | 仓库内 `grep -rl "import signal" src/gwb` 仅命中 `signals.py`；行为由 `tests/test_terminate.py::test_terminate_tree_graceful_then_kill`（CTRL_BREAK → 强杀）覆盖 |
| W-04 绝对路径与归一化（8.3 / subst / 符号链接 / junction） | `src/gwb/files/paths.py`（`resolve_real`）、`src/gwb/files/access.py`（`PathGuard`） | `tests/test_paths.py::test_is_absolute_accepts_windows_forms`、`test_is_absolute_rejects_relative_forms`、`test_resolve_real_expands_83_short_names`、`test_resolve_real_resolves_subst_drives`；`tests/test_access.py::test_symlink_escape_is_rejected`、`test_junction_escape_is_rejected`、`test_extended_prefix_cannot_bypass`、`test_83_short_name_cannot_bypass`、`test_subst_drive_cannot_bypass` |
| W-05 追加写入 | `src/gwb/files/write.py`（`a` 模式 + 缺失换行补齐） | `tests/test_write.py::test_append_concatenates`、`test_append_adds_missing_newline`、`test_append_creates_file_with_parents`、`test_append_to_empty_file_gets_no_newline` |
| W-06 只读文件与权限语义 | `src/gwb/files/write.py`（只读检测，报错保留原文件）、`src/gwb/files/access.py`（黑名单守卫） | `tests/test_write.py::test_readonly_overwrite_refused_and_clean`、`test_atomic_write_readonly_target_wrapped_and_cleaned`；`tests/test_access.py::test_sensitive_locations_are_rejected`、`test_sensitive_paths_content` |
| W-07 换行与编码（UTF-8 / CRLF / BOM） | `src/gwb/files/read.py`、`write.py`、`edit.py` | `tests/test_read.py::test_bom_stripped`、`test_crlf_line_endings`、`test_nul_beyond_sniff_window_is_text`；`tests/test_edit.py::test_lf_file_replacement_with_newline`、`test_crlf_file_replacement_expanded_to_crlf`、`test_bom_and_chinese_preserved_bytewise`、`test_gbk_file_refused_and_unchanged` |
| W-08 长路径 | `src/gwb/files/paths.py`（`long_path`，>240 字符加 `\\?\`）、`packaging/gwb.exe.manifest`（`longPathAware`） | `tests/test_paths.py::test_long_path_prefix_threshold`、`test_long_path_unc_is_always_extended`、`test_deep_long_path_write_and_read`；`scripts/build_exe.py` 构建时校验 manifest 含 `longPathAware` |
| W-09 单实例 | `src/gwb/single_instance.py`（pid 文件 + ctypes 探活）、`src/gwb/cli.py`（serve/stop） | `tests/test_single_instance.py::test_pid_file_roundtrip`、`test_stop_process_kills_grandchild_tree`；`tests/test_serve_e2e.py::test_second_instance_exits_while_the_first_serves` |
| W-10 隧道（Tailscale / Cloudflare） | `src/gwb/tunnels/`（`manager.py`、`tailscale.py`、`cloudflare.py`、`base.py`） | `tests/test_tunnels.py::test_start_tailscale_success`、`test_start_cloudflare_success`、`test_serve_construction_failure_cleans_pid_and_tunnel`、`test_serve_no_tunnel_skips_start_and_serves_loopback`；真机实测：2026-12-04，Tailscale Funnel（地址稳定）与 Cloudflare Quick Tunnel（重启换址）均已完成真实 OAuth 注册与 `server_info`/工具调用验证 |
| W-11 打包与 CI | `packaging/`（spec + manifest）、`scripts/build_exe.py`、`scripts/smoke_exe.py`、`.github/workflows/ci.yml` | CI 三个作业（test → build → release，`windows-latest`）；手工实测：2026-12-03，本地构建产物 `dist/gwb.exe` 冒烟 7/7 通过（`--help`、`init`、`doctor`、stdio 握手、Code Mode、`serve`+`/healthz`+`stop`、`status`） |
| W-12 TUI 向导与主界面 | `src/gwb/tui/`（`wizard.py`、`main.py`、`runner.py`、`headless.py`） | `tests/test_tui.py::test_wizard_defaults_and_live_preview`、`test_wizard_public_mode_requires_https`、`test_run_setup_falls_back_on_textual_crash`、`test_main_screen_addresses_and_password`；Windows Terminal / conhost 真实终端验收：待实测 |
| W-13 路径比较大小写不敏感 | `src/gwb/files/paths.py`（`resolve_real`/`is_within`，normcase）、`src/gwb/runtime/claims.py`（写认领） | `tests/test_paths.py::test_resolve_real_is_case_insensitive`、`test_is_within_ignores_case_and_slashes`；`tests/test_access.py::test_multiple_roots_and_case_insensitivity`；`tests/test_runtime.py::test_claims_conflict_matches_equal_ancestor_descendant` |
| W-14 危险命令拦截 | `src/gwb/security/`（`guard.py`、`rules.py`、三个解析器、`lexer_posix.py`、`wrappers.py`、`approvals.py`） | `tests/test_guard.py`（表驱动：拦截/放行/变形）、`tests/test_rules.py::test_powershell_remove_recursive`、`test_cmd_blocked`、`test_git_reset_hard`、`test_xargs_destructive` 等；`tests/test_parser_ps_cmd.py`、`tests/test_lexer_posix.py`、`tests/test_wrappers.py`；审批：`tests/test_approvals.py::test_approve_then_consume_is_one_time_and_session_scoped`、`test_consume_requires_exact_command_string` |

## 端到端验收清单（10 步）

逐项执行「操作」，核对「预期」，完成后勾选。建议先 `git clone` 源码安装一次、
再以 Release exe 安装一次，分别走第 1 步。

- [x] **步骤 1 · 源码与 exe 各启动一次** — 操作：`uv run gwb doctor` 与
  `gwb.exe doctor`（Release 版）。预期：两者所有检查全绿（`local` 模式下隧道
  二进制缺失不算失败）。（2026-12-04 实测通过：两者均 6/6 OK）
- [x] **步骤 2 · Gemini 注册成功** — 操作：`gemini.google.com/customize/connectors`
  新建连接器，粘贴 `gwb url`（或 serve 打印的）MCP 地址，Client ID / Secret 留空，
  授权页粘贴 owner 口令。预期：注册成功；对话中 `@` 连接器后 `server_info` 返回
  正确的公网地址与工作区根目录。（2026-12-04 实测通过）
- [x] **步骤 3 · 真实项目操作** — 操作：在一个真实项目里依次调用 `list_dir`、
  `read_file`、`grep_search`、`find_by_name`、`edit_file`、`run_command`（先
  `git status`，再一条测试命令如 `python -V`）。预期：全部成功，输出正确，
  编辑后文件内容逐字节符合预期。（2026-12-04 实测通过）
- [x] **步骤 4 · 批量操作走 Code Mode** — 操作：一次多文件批量修改（如「把
  所有 TODO 注释加上日期」）交给 `execute`。预期：片段执行成功，
  `poll_execution` 能取到日志与结果，多个文件都被正确修改。（2026-12-04 实测通过）
- [x] **步骤 5 · 危险命令审批链路** — 操作：让 Gemini 运行 Git Bash
  `rm -rf <临时目录>` 与 PowerShell `Remove-Item -Recurse -Force <临时目录>`。
  预期：两次都被拒绝并给出审批 id；owner 在 `/web` 批准后，同一命令加
  `Confirm=true` 重试成功。（2026-12-04 实测通过）
- [x] **步骤 6 · 敏感路径与越界写入** — 操作：尝试读 `%USERPROFILE%\.ssh` 下
  的文件；尝试写工作区之外的路径。预期：两者都被拒绝，错误信息明确。（2026-12-04 实测通过）
- [x] **步骤 7 · 会话写认领** — 操作：两个 Gemini 会话先后写同一文件。
  预期：第二个会话被拒（路径与已认领路径冲突）。（2026-12-04 实测通过）
- [x] **步骤 8 · 两种隧道各走通一次** — 操作：Tailscale 与 Cloudflare 模式各
  注册、调用一次；再重启服务。预期：注册与调用成功；cloudflare 重启后地址更新
  并重新注册，tailscale 地址稳定。（2026-12-04 实测通过）
- [x] **步骤 9 · 重启行为与干净停止** — 操作：重启服务，随后 `gwb stop`。
  预期：重启后配置、owner 口令与 DPAPI 加密持久化的 OAuth token 保持有效（无需重新授权，除非改口令、撤销或 `tokens.dat` 损坏）；
  `stop` 后 `gwb status` 报告未运行，无残留子进程（任务管理器核对）。（2026-12-04 实测通过）
- [ ] **步骤 10 · 卸载清理** — 操作：按 README「卸载」一节执行。预期：服务、
  计划任务、`%USERPROFILE%\.gemini-win-bridge` 全部清除，无残留。（暂缓：继续使用中）

## 已知限制

- **OAuth token 使用 Windows DPAPI 加密持久化（`tokens.dat`，格式版本 `v=1`）**：
  同机同 Windows 用户重启 `gwb serve` 后自动加载、无需重新授权；换用户或换机器
  不可解；`tokens.dat` 损坏、版本高于当前支持或改口令（`gwb password`）时自动清空，
  客户端需重新授权一次。授权码与待同意请求 10 分钟（600 秒）过期，保存在内存中。
- **写前快照边界**：`write_file` / `edit_file` 落盘前会在配置目录 `history/` 下保存
  原文件字节（每会话最近 50 次且总量不超过 200 MB），可在 `/web` 一键恢复；经
  `run_command` 触发的命令删除不做拦截式备份。
- **Toast 通知**：`gwb init` / `serve` 注册每用户 HKCU AppId `gwb.bridge`（失败回退
  PowerShell AppId）；同审批 id 去重，10 秒窗口内多条审批合并为汇总通知，重启重置。
- **trycloudflare 地址每次重启变化**；Tailscale 地址稳定，但需在管理后台开启
  Funnel 与 HTTPS 证书。
- **Google 按 hostname 绑定连接器**，同一 hostname 只能挂一个连接器。
- **危险命令拦截无法穷举**：覆盖任务书 §2.6 列举的形态及计划 D1–D3 的保守补充；
  别名函数、下载后执行的脚本内容、编码混淆过的不常见变形可能漏判；PowerShell
  `-Force` 单独出现不算递归删除（D2）。
- **stdio 模式没有审批页**，危险命令永远不可用（拒绝信息建议改用 `serve`）。
- **Code Mode 限制**：单次执行最多 64 次工具调用、6 个并发、120 秒、总输出
  10 MB；不允许并发 `await`（asyncio 不被放行）；`str.format` 系列被禁（用
  f-string）；预注入名字（`tools`/`json`/`print`）不可重绑定；stdout 只走协议
  通道，`print` 输出到执行日志。
- **审批先消费后启动**：批准所消费的一次性配额发生在命令能否实际启动（如
  shell 路径有效）验证之前。审批 5 分钟过期、最多 64 条待处理；会话 2 小时
  闲置清理。
- **长路径**：exe manifest 已声明 `longPathAware`，但系统策略
  `LongPathsEnabled` 关闭时仍可能失败。
- **文本按 UTF-8 处理，Office/PDF 支持只读抽取**：读取文本时自动去除 BOM；非 UTF-8
  文本（如 GBK）按二进制拒绝读取/编辑；`.docx`/`.xlsx`/`.pptx`（标准库零依赖）与
  `.pdf`（`pypdf` 纯 Python 单一依赖）支持只读文本抽取，加密 PDF 或损坏压缩包报错拒绝。
- **读文件单次最多 800 行 / 45 KB**；`run_command` 输出上限 10 KB（10240 字节，
  超出截断并标注）。
- **Windows `taskkill /T` 是强杀**：进程没有机会清理临时文件；MSYS fork/exec
  出的孙进程不在 Windows 进程树内、taskkill 够不到（由 Job Objects 覆盖，
  taskkill 作为兜底保留）。
- **PowerShell + DETACHED 为 no-op**：`shell=powershell` 时 `IsDaemon` 失效
  （退化为普通运行）；默认 `git-bash` 不受影响。
- **cmd 引号内 `%VAR%` 的延迟展开判定为近似**（保守处理）。
- **`--no-tunnel` 在 tailscale 模式下跳过残留 funnel 清理**：指向死端口的
  stale funnel 会保留到下次正常 `serve` 或手动 `tailscale funnel off`。
- **未签名 exe**：首次运行触发 SmartScreen 警告，需「更多信息 → 仍要运行」。
- **TUI 文件夹选择器证据**：`src/gwb/tui/wizard.py` 中的 `FolderPickerScreen`
  基于 Textual `DirectoryTree` 实现，供向导选择工作区目录。
- **只读端点 `/mcp/readonly` 与会话围栏边界**：`/mcp/readonly` 仅注册只读工具并
  通过 `server:read` scope 隔离；`write_fence` / `full_jail` 围栏约束文件工具及
  `run_command` 的初始 `cwd`，命令内部显式跨目录路径仍由三套 shell 命令守卫处理。
  全局急停（`emergencyReadonly` / `/web/emergency` / `gwb stop-writes`）状态落盘，
  重启后保持直到手动解除。
- **exe 冒烟覆盖** help / init / doctor / stdio / Code Mode / serve / status
  七步；TUI 真实终端与真实隧道需手工验收（本文件「待实测」条目）。
- **审计记录保留 200 条**，更早的活动被淘汰。
