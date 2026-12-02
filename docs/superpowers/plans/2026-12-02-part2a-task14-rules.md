# gemini-win-bridge 实施计划 · 第 2a 部分 · Task 14：规则表

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 规则表：输入一条「简单命令」的参数列表（已是纯文本），输出命中类别与原因，或 `None` 表示放行。只做名称与参数模式匹配，不做解析。

**Spec:** 设计文档 §5.6 规则表；任务书 §2.6.3、W-14。

**Files:** Create `src/gwb/security/rules.py`, `tests/test_rules.py`

**口径（本任务定，须用户确认，见「待确认」）：**
- D1 `rm` 仅在带递归标志（`-r`/`-R`/`--recursive`，含 `-rf`/`-fr` 组合）时拦截；`rm -f 单文件` 放行。
- D2 PowerShell `Remove-Item` 及别名仅在带 `-Recurse`（含缩写，如 `-r`/`-Rec`）时拦截；仅 `-Force` 放行，与 D1 同口径。
- D3 设计文档清单之外的保守补充（均只会「多拦」，不会少拦）：`find -delete`；重定向到裸设备；`git -c`/`config` 增补 `core.hookspath`、`init.templatedir`、`credential.helper`；`GIT_*` 环境键增补 `GIT_SSH`、`GIT_ASKPASS`、`GIT_TEMPLATE_DIR`、`GIT_CONFIG_*`；POSIX 下 `reg delete`；PowerShell 的 `start-process`/`invoke-command`/`start-job` 等归「需审批」；`-File`、位置参数脚本、`bash x.sh` 这类「运行脚本文件」归「需审批」（无法审查脚本内容）。

### 完整代码：`src/gwb/security/rules.py`

```python
import re
from dataclasses import dataclass

GIT_ENV_KEYS = frozenset({"GIT_SSH_COMMAND", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER",
                          "GIT_EXTERNAL_DIFF", "GIT_SSH", "GIT_ASKPASS", "GIT_TEMPLATE_DIR"})
GIT_ENV_PREFIXES = ("GIT_CONFIG_",)
GIT_CONFIG_KEYS = frozenset({"core.sshcommand", "core.editor", "core.pager", "core.fsmonitor",
                             "core.askpass", "sequence.editor", "diff.external", "gpg.program",
                             "sendemail.sendmailcmd", "core.hookspath", "init.templatedir",
                             "credential.helper"})
GIT_CONFIG_SUFFIXES = (".cmd", ".clean", ".smudge", ".textconv")
DESTRUCTIVE = {"rm", "unlink", "shred", "chmod", "chown", "chgrp"}
INTERPRETERS = {"sh", "bash", "powershell", "pwsh", "cmd", "python", "python3", "perl", "ruby",
                "node", "env", "sudo"}
DISK_TOOLS = {"dd", "diskpart", "format", "wipefs", "blkdiscard"}
POWER_TOOLS = {"shutdown", "reboot", "halt", "poweroff"}
PS_REMOVE = {"remove-item", "ri", "rm", "rmdir", "rd", "del", "erase"}
PS_DISK = {"format-volume", "format", "diskpart", "remove-partition", "initialize-disk", "clear-disk"}
PS_POWER = {"stop-computer", "restart-computer"}
PS_DYNAMIC = {"invoke-expression", "iex", "clear-recyclebin", "start-process", "saps",
              "invoke-command", "icm", "start-job", "sajb", "register-scheduledtask"}
CMD_DELETE = {"del", "erase"}
CMD_RMDIR = {"rmdir", "rd"}
_DEVICE = re.compile(r"^(\\\\\.\\physicaldrive\d+|\\\\\.\\[a-z]:|\\\\\?\\physicaldrive\d+|\\\\\?\\[a-z]:|//\?/physicaldrive\d+|//\?/[a-z]:|\\\\\.\\com\d|/dev/(sd[a-z]|hd[a-z]|nvme|disk|mmcblk))", re.I)
_GIT_VALUED = {"-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
_XARGS_VALUED = {"-I", "-n", "-P", "-d", "-E", "-s", "-L", "-a", "-o", "-S"}


@dataclass(frozen=True)
class Rule:
    category: str  # delete | disk | power | git | dynamic
    reason: str


def base_name(name: str) -> str:
    name = name.lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return name[:-4] if name.endswith(".exe") else name


def short_flag(argv: list[str], short: str, long: str) -> bool:
    """True when -short (bundled like -rf counts) or --long is present before a bare --."""
    for raw in argv:
        if raw == "--":
            return False
        a = raw.lower()
        if a == long or a.startswith(long + "="):
            return True
        if a.startswith("-") and not a.startswith("--") and short in a[1:]:
            return True
    return False


def ps_param(argv: list[str], name: str) -> bool:
    """PowerShell parameter with abbreviation: -Rec matches -Recurse."""
    for a in argv[1:]:
        if a.startswith("-") and len(a) > 1:
            p = a[1:].split(":")[0].lower()
            if p and name.startswith(p):
                return True
    return False


def cmd_flag(argv: list[str], name: str) -> bool:
    return any(a.lower() == "/" + name for a in argv[1:])


def git_key_rule(key: str) -> Rule | None:
    k = key.strip().lower()
    if k in GIT_CONFIG_KEYS or k.endswith(GIT_CONFIG_SUFFIXES):
        return Rule("git", f"git configuration key {k} can run arbitrary commands")
    return None


def git_env_rule(assigns: dict[str, str]) -> Rule | None:
    for key in assigns:
        up = key.upper()
        if up in GIT_ENV_KEYS or up.startswith(GIT_ENV_PREFIXES):
            return Rule("git", f"environment variable {up} overrides git behaviour")
    return None


def redirect_rule(targets: list[str]) -> Rule | None:
    for t in targets:
        if _DEVICE.match(t.strip()):
            return Rule("disk", f"output is redirected to a raw device ({t})")
    return None


def check(shell: str, argv: list[str]) -> Rule | None:
    if not argv:
        return None
    name = base_name(argv[0])
    fn = {"git-bash": _posix, "powershell": _powershell, "cmd": _cmd}.get(shell)
    return fn(name, argv) if fn else Rule("dynamic", "unknown shell")


def _posix(name: str, argv: list[str]) -> Rule | None:
    if any(_DEVICE.match(a) for a in argv):
        return Rule("disk", "command references a raw device")
    if name in DISK_TOOLS or name.startswith("mkfs"):
        return Rule("disk", f"{name} writes to raw disks")
    if name in POWER_TOOLS:
        return Rule("power", f"{name} shuts down or restarts the machine")
    if name == "shred":
        return Rule("delete", "shred overwrites files beyond recovery")
    if name == "rm" and short_flag(argv[1:], "r", "--recursive"):
        return Rule("delete", "rm deletes directories recursively")
    if name == "reg" and len(argv) > 1 and argv[1].lower() == "delete":
        return Rule("delete", "reg delete removes registry keys")
    if name == "forfiles" and cmd_flag(argv, "c"):
        return Rule("dynamic", "forfiles runs an arbitrary command")
    if name == "git":
        return _git(argv)
    if name == "find":
        return _find(argv)
    if name == "xargs":
        return _xargs(argv)
    return None


def _git(argv: list[str]) -> Rule | None:
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i].startswith("--config-env="):
            hit = git_key_rule(argv[i].split("=", 1)[1].split("=", 1)[0])
            if hit:
                return hit
            i += 1
        elif argv[i] in ("-c", "--config-env") and i + 1 < len(argv):
            hit = git_key_rule(argv[i + 1].split("=", 1)[0])
            if hit:
                return hit
            i += 2
        elif argv[i] in _GIT_VALUED and i + 1 < len(argv):
            i += 2
        else:
            i += 1
    sub = argv[i].lower() if i < len(argv) else ""
    rest = argv[i + 1:]
    if sub == "reset" and "--hard" in rest:
        return Rule("git", "git reset --hard discards uncommitted changes")
    if sub == "clean" and short_flag(rest, "f", "--force"):
        return Rule("git", "git clean -f deletes untracked files")
    if sub == "push" and any(a in ("-f", "--force", "--mirror", "--force-if-includes")
                             or a.startswith("+") for a in rest):
        return Rule("git", "git push --force rewrites remote history")
    if sub == "config":
        read = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list",
                "--name-only", "--show-origin"}
        names = [a for a in rest if not a.startswith("-")]
        if not any(a in read for a in rest) and len(names) >= 2:
            return git_key_rule(names[0])
    return None


def _find(argv: list[str]) -> Rule | None:
    i = 1
    while i < len(argv):
        a = argv[i].lower()
        if a == "-delete":
            return Rule("delete", "find -delete removes everything it matches")
        if a in ("-exec", "-execdir", "-ok", "-okdir"):
            if i + 1 >= len(argv) or argv[i + 1].startswith("-"):
                return Rule("delete", f"find {a} has no inspectable command")
            tool = base_name(argv[i + 1])
            if tool in DESTRUCTIVE or tool in INTERPRETERS:
                return Rule("delete", f"find {a} runs {tool}")
            j = i + 2
            while j < len(argv) and argv[j] not in (";", "+"):
                j += 1
            i = j + 1
            continue
        i += 1
    return None


def _xargs(argv: list[str]) -> Rule | None:
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in _XARGS_VALUED else 1
    if i < len(argv):
        tool = base_name(argv[i])
        if tool in DESTRUCTIVE or tool in INTERPRETERS or tool in {"rmdir", "git"}:
            return Rule("delete", f"xargs runs {tool}")
    return None


def _powershell(name: str, argv: list[str]) -> Rule | None:
    if any(_DEVICE.match(a) for a in argv):
        return Rule("disk", "command references a raw device")
    if name in PS_DISK:
        return Rule("disk", f"{name} formats or wipes disks")
    if name in PS_POWER:
        return Rule("power", f"{name} shuts down or restarts the machine")
    if name in PS_DYNAMIC:
        return Rule("dynamic", f"{name} runs commands that cannot be inspected")
    if name in PS_REMOVE and ps_param(argv, "recurse"):
        return Rule("delete", "Remove-Item deletes directories recursively")
    if name in ("shutdown", "forfiles"):
        return _cmd(name, argv)
    return None


def _cmd(name: str, argv: list[str]) -> Rule | None:
    if any(_DEVICE.match(a) for a in argv):
        return Rule("disk", "command references a raw device")
    if name in CMD_DELETE and cmd_flag(argv, "s"):
        return Rule("delete", "del /s deletes files from all subdirectories")
    if name in CMD_RMDIR and cmd_flag(argv, "s"):
        return Rule("delete", "rmdir /s deletes directories recursively")
    if name in {"format", "diskpart"}:
        return Rule("disk", f"{name} formats or wipes disks")
    if name == "shutdown":
        return Rule("power", "shutdown turns off or restarts the machine")
    if name == "reg" and len(argv) > 1 and argv[1].lower() == "delete":
        return Rule("delete", "reg delete removes registry keys")
    if name == "forfiles" and cmd_flag(argv, "c"):
        return Rule("dynamic", "forfiles runs an arbitrary command")
    return None
```

### 测试场景：`tests/test_rules.py`（表驱动，`check(shell, argv)`）

**git-bash 拦截（期望类别）：**
- [ ] `rm -rf /`、`rm -r build`、`rm -R x`、`rm -Rf /`、`rm --recursive x`、`rm -fr x` → delete；`rm -f x.txt`、`rm x.txt` → None
- [ ] `shred x` → delete；`dd if=a of=b`、`mkfs.ext4 /dev/sda`、`diskpart`、`format D:`、`wipefs -a x` → disk
- [ ] `shutdown -h now`、`reboot`、`halt`、`poweroff` → power
- [ ] `reg delete HKCU\\X /f` → delete
- [ ] `git reset --hard HEAD~1`、`git -C repo reset --hard` → git；`git reset --soft HEAD~1` → None
- [ ] `git clean -f`、`git clean -fd`、`git clean -xdf`、`git clean --force` → git；`git clean -n` → None
- [ ] `git push --force origin main`、`git push -f`、`git push origin +main` → git；`git push -u origin main`、`git push --follow-tags` → None
- [ ] `git -c core.editor=x commit`、`git -c diff.external=x log`、`git -c filter.x.clean=x status`、`git --config-env=core.pager=NOPE commit` → git；`git -c user.name=x commit` → None
- [ ] `git config --global core.pager x`、`git config gpg.program x` → git；`git config core.pager`（读）、`git config --get core.editor`、`git config user.name x` → None
- [ ] `find . -name x -exec rm {} +`、`find . -execdir sh -c "x" ;`、`find . -delete` → delete；`find . -name "*.py" -exec grep foo {} +` → None
- [ ] `xargs rm`、`xargs -0 -I{} unlink`、`xargs -n 1 sh` → delete；`xargs grep`、`xargs -0 cat`、`ls | xargs`（仅 `xargs` 一个词）→ None
- [ ] `redirect_rule(["/dev/sda"])`、`redirect_rule(["\\\\.\\PhysicalDrive0"])` → disk；`redirect_rule(["out.txt"])` → None
- [ ] `git_env_rule({"GIT_EDITOR": "x"})`、`git_env_rule({"GIT_CONFIG_KEY_0": "core.pager"})` → git；`git_env_rule({"PATH": "x"})`、`git_env_rule({})` → None

**PowerShell 拦截：**
- [ ] `Remove-Item -Recurse x`、`rm -Recurse -Force x`、`ri -r x`、`rmdir -Rec x`、`rd -R x`、`del -r -fo x`、`erase -Recurse: x` → delete
- [ ] `rm x.txt`、`Remove-Item -Force x.txt`、`del x.txt` → None
- [ ] `Format-Volume D`、`diskpart`、`Stop-Computer`、`Restart-Computer`、`Invoke-Expression "x"`、`iex "x"`、`Clear-RecycleBin -Force`、`Start-Process cmd`、`shutdown /s /t 0` → 对应类别（shutdown 为 power）

**cmd 拦截：**
- [ ] `del /s /q x`、`erase /S x`、`rmdir /s /q x`、`rd /S x` → delete；`del x.txt`、`rmdir x` → None
- [ ] `format D:`、`diskpart`、`shutdown /s /t 0`、`reg delete HKCU\\X` → 对应类别

**放行白名单（三种 shell 都返回 None）：** `npm test`、`git status`、`python -m pytest`、`npm run build`、`dir`、`ls -la`。

**验收：** `uv run pytest tests/test_rules.py -q` 全绿。提交 `feat: dangerous command rule table`。
