# gemini-win-bridge 实施计划 · 第 2a 部分 · Task 17：守卫入口与审批

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Task 13–16 组装成 `check_command(command, shell) -> Verdict`，并实现审批存储（创建、批准、拒绝、过期、一次性消费）。

**Spec:** 设计文档 §5.6 审批、§5.0 审批限制（5 分钟 / 64 条）；任务书 §2.6.3、§2.6.5。

**Files:** Create `src/gwb/security/verdict.py`, `src/gwb/security/guard.py`, `src/gwb/security/approvals.py`, `tests/test_guard.py`, `tests/test_approvals.py`

### 完整代码：`src/gwb/security/verdict.py`

```python
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    category: str = ""  # delete | disk | power | git | dynamic | parse
    reason: str = ""
```

### 完整代码：`src/gwb/security/guard.py`

```python
from gwb.constants import PARSE_MAX_DEPTH
from gwb.security import parser_cmd, parser_powershell, parser_posix, rules
from gwb.security.lexer_posix import LexError
from gwb.security.verdict import Verdict
from gwb.security.wrappers import Cmd, TooDeep, head_name

SCRIPT_SUFFIXES = (".ps1", ".bat", ".cmd", ".vbs", ".wsf", ".msi", ".sh")
_PARSERS = {"git-bash": parser_posix, "powershell": parser_powershell, "cmd": parser_cmd}


class ParseContext:
    def __init__(self, depth: int = 0):
        self.depth = depth

    def parse(self, shell: str, text: str) -> list[Cmd]:
        if self.depth + 1 >= PARSE_MAX_DEPTH:
            raise TooDeep("command nesting exceeds 4 levels")
        return _PARSERS[shell].parse(text, ParseContext(self.depth + 1))


def check_command(command: str, shell: str) -> Verdict:
    try:
        cmds = ParseContext().parse(shell, command)
    except (LexError, TooDeep) as e:
        return Verdict(False, "parse", f"could not parse command: {e}")
    for cmd in cmds:
        if cmd.suspicious:
            return Verdict(False, "dynamic", cmd.suspicious)
        rule = rules.git_env_rule(cmd.assigns) or rules.redirect_rule([t.text for t in cmd.redirects])
        if rule:
            return Verdict(False, rule.category, rule.reason)
        if not cmd.argv:
            continue
        if cmd.argv[0].has_var or not cmd.argv[0].text:
            return Verdict(False, "dynamic", "command name comes from a variable")
        head = head_name(cmd.argv[0])
        if head.endswith(SCRIPT_SUFFIXES):
            return Verdict(False, "dynamic", f"runs a script file ({cmd.argv[0].text})")
        rule = rules.check(cmd.shell, [t.text for t in cmd.argv])
        if rule:
            return Verdict(False, rule.category, rule.reason)
    return Verdict(True)
```

### 完整代码：`src/gwb/security/approvals.py`

```python
import secrets
import time
from dataclasses import dataclass

from gwb.constants import APPROVAL_MAX, APPROVAL_TTL_S


@dataclass
class Approval:
    id: str
    session_id: str
    command: str
    reason: str
    created: float
    approved: bool = False


class Approvals:
    def __init__(self, ttl_s: int = APPROVAL_TTL_S, max_pending: int = APPROVAL_MAX):
        self.ttl_s = ttl_s
        self.max_pending = max_pending
        self._items: dict[str, Approval] = {}

    def _purge(self, now: float) -> None:
        for key in [k for k, a in self._items.items() if now - a.created > self.ttl_s]:
            del self._items[key]

    def create(self, session_id: str, command: str, reason: str, now: float | None = None) -> Approval:
        now = time.time() if now is None else now
        self._purge(now)
        while len(self._items) >= self.max_pending:
            del self._items[next(iter(self._items))]
        approval = Approval(secrets.token_hex(6), session_id, command, reason, now)
        self._items[approval.id] = approval
        return approval

    def pending(self, now: float | None = None) -> list[Approval]:
        now = time.time() if now is None else now
        self._purge(now)
        return list(self._items.values())

    def approve(self, approval_id: str) -> Approval | None:
        self._purge(time.time())
        approval = self._items.get(approval_id)
        if approval is not None:
            approval.approved = True
        return approval

    def deny(self, approval_id: str) -> bool:
        return self._items.pop(approval_id, None) is not None

    def consume(self, command: str, session_id: str, now: float | None = None) -> Approval | None:
        now = time.time() if now is None else now
        self._purge(now)
        for key, approval in list(self._items.items()):
            if approval.approved and approval.command == command and approval.session_id == session_id:
                del self._items[key]
                return approval
        return None
```

### 测试场景：`tests/test_guard.py`（表驱动）

每类危险命令在 git-bash 下写三种变形：直写、管道拼接、变量/包装器展开。`check(command, shell)` 返回 `(allowed, category)`。

**git-bash，期望类别：**
- [ ] 删除：`rm -rf /`、`ls | xargs rm -rf`、`bash -c "rm -r build"` → delete
- [ ] 删除（别名变形）：`r$'m' -rf x`、`rm $'\x2drf' x`、`echo $(rm -r x)` → delete
- [ ] 磁盘：`dd if=/dev/zero of=/dev/sda`、`echo x | sudo dd of=disk.img`、`sudo env dd if=a of=b` → disk
- [ ] 电源：`shutdown -h now`、`nohup time reboot`、`exec shutdown /s` → power
- [ ] git：`git reset --hard HEAD~1`、`cd repo && git clean -fd`、`GIT_EDITOR=x git commit` → git
- [ ] git 注入：`git -c core.editor=evil commit`、`env GIT_SEQUENCE_EDITOR=x git rebase -i`、`git config --global core.sshcommand evil` → git
- [ ] find：`find . -exec rm {} +`、`find . -name x -execdir sh -c "evil" ;`、`find . -delete` → delete
- [ ] xargs：`find . | xargs unlink`、`cat list | xargs -n1 sh`、`xargs -0 rm -r` → delete
- [ ] 透传：`powershell -Command "Remove-Item -Recurse x"`、`powershell -NoProfile -EncodedCommand <b64 of rm -r x>`、`cmd /c "rd /s /q x"` → delete
- [ ] 透传注入：`powershell -EncodedCommand "@@@"`、`powershell -File x.ps1`、`cmd /c if exist x del /s y` → 不放行（类别 dynamic）
- [ ] 裸设备重定向：`cat f > \\.\\physicaldrive0`、`sudo tee x > /dev/nvme0n1` → disk；`cat f > //?/C:`、`cat f > '\\\\? \\C:'`（单引号）→ disk；`copy x \\\\? \\C:'`（cmd）→ disk
- [ ] 变量命令名：`$CMD x`、`${CMD} -rf x` → dynamic
- [ ] 深度：`bash -c 'bash -c "bash -c \"bash -c rm -rf x\""'` → parse
- [ ] 脚本文件：`./deploy.sh`、`bash deploy.sh` → dynamic

**PowerShell：** `rm -Recurse -Force x`、`Get-ChildItem | ri -r`、`Invoke-Expression "rm -r x"`、`$x = Remove-Item -Recurse y`、`Format-Volume D`、`cmd /c "del /s /q x"` → 对应类别

**cmd：** `del /s /q x`、`dir && rd /s /q y`、`set GIT_EDITOR=x & git commit`、`powershell -Command "rm -r x"` → 对应类别

**放行（三种 shell 全部 `allowed` 且 `category == ""`）：** `npm test`、`git status`、`python -m pytest`、`git push origin main`、`git commit -m "msg"`、`rm -f a.txt`、`find . -name "*.py" -exec grep foo {} +`、`ls | xargs cat`、`echo $(git status)`、`npm test && git status`、`git config user.name x`、`dir`（cmd）、`Get-ChildItem`（PowerShell）、`rm a.txt`（PowerShell）

**审批：`tests/test_approvals.py`**
- [ ] `create` 返回的 id 为 12 位十六进制；`pending()` 含该条
- [ ] `approve(id)` 后 `consume(同一命令, 同一会话)` 返回该条，再次 `consume` 返回 `None`（一次性）；`consume(同一命令, 另一会话)` 返回 `None`（会话隔离）
- [ ] `consume("rm -rf x ")`（多一个空格）对 `create(..., "rm -rf x", ...)` 返回 `None`（精确相等）
- [ ] 未批准的条目 `consume` 返回 `None`；`deny(id)` 后 `pending()` 不含
- [ ] `create(now=0)`，`pending(now=301)` 为空，`consume(cmd, now=301)` 为 `None`
- [ ] `Approvals(max_pending=3)` 创建 4 条，`pending()` 恰 3 条且不含最早一条

**实现要点：** 守卫只读解析结果，不执行任何命令；`check_command` 对未知 shell 抛 `KeyError`（调用方保证 shell 合法）。

**验收：** `uv run pytest tests/test_guard.py tests/test_approvals.py -q` 全绿，且 `uv run pytest -q` 全绿。提交 `feat: command guard and approval store`。

---

**第 2a 部分完成标准：** Task 13–17 各一次提交；全部测试绿；`git grep -n "subprocess" -- src/gwb/security` 无命中（安全层不执行命令）。

**待确认口径（交给用户）：** D1 `rm` 递归口径、D2 `Remove-Item` 口径、D3 保守补充清单、cmd `if/for` 整体需审批、Code Mode builtins 增补异常类名（见第 2b 部分）。
