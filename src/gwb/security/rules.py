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
PERSISTENCE_PATH_SUFFIXES = (
    "/.git/hooks",
    "/.git/config",
    "/.bashrc",
    "/.bash_profile",
    "/.profile",
    "/.zshrc",
    "/.zprofile",
    "/profile.ps1",
    "/microsoft.powershell_profile.ps1",
    "/microsoft.vscode_profile.ps1",
    "/start menu/programs/startup",
)
PERSISTENCE_REG_KEYS = (
    "\\software\\microsoft\\windows\\currentversion\\run",
    "\\software\\microsoft\\windows\\currentversion\\runonce",
)
POSIX_WRITE_TOOLS = frozenset(
    {"cp", "mv", "install", "tee", "ln", "touch", "truncate", "dd", "sed", "chmod"}
)
PS_WRITE_TOOLS = frozenset(
    {
        "set-content",
        "sc",
        "add-content",
        "ac",
        "out-file",
        "copy-item",
        "cp",
        "cpi",
        "move-item",
        "mv",
        "mi",
        "new-item",
        "ni",
        "tee-object",
        "tee",
    }
)
CMD_WRITE_TOOLS = frozenset({"copy", "xcopy", "move", "robocopy", "ren", "rename", "mklink"})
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


def is_persistence_target(raw: str) -> str | None:
    """Return a reason if *raw* points to a persistence file/folder, else None."""
    norm = raw.strip().strip("\"'").replace("\\", "/").lower()
    if not norm:
        return None
    # Strip optional dd/sed-style key=prefix (e.g. of=.git/config).
    if "=" in norm and norm.split("=", 1)[0] in {"of", "filepath", "path", "destination"}:
        norm = norm.split("=", 1)[1].strip("\"'")
    while norm.startswith("./"):
        norm = norm[2:]
    check_norm = "/" + norm if not norm.startswith("/") else norm
    for suffix in PERSISTENCE_PATH_SUFFIXES:
        if check_norm.endswith(suffix) or f"{suffix}/" in check_norm:
            return f"writes to persistence target ({raw.strip()})"
    return None


def _is_persistence_reg(raw: str) -> bool:
    norm = raw.strip().strip("\"'").replace("/", "\\").lower()
    return any(key in norm for key in PERSISTENCE_REG_KEYS)


def _persistence_write_rule(argv: list[str], write_tools: frozenset[str], name: str) -> Rule | None:
    if name in write_tools:
        for arg in argv[1:]:
            if arg.startswith("-") and "=" not in arg:
                continue
            reason = is_persistence_target(arg)
            if reason:
                return Rule("persistence", reason)
    if name == "schtasks" and any(a.lower() in {"/create", "-create"} for a in argv[1:]):
        return Rule("persistence", "schtasks /create registers a scheduled task")
    if name == "reg" and len(argv) > 1 and argv[1].lower() in {"add", "import"}:
        if any(_is_persistence_reg(a) for a in argv[2:]):
            return Rule("persistence", "reg modifies Run/RunOnce startup key")
    return None


def redirect_rule(targets: list[str]) -> Rule | None:
    for t in targets:
        if _DEVICE.match(t.strip()):
            return Rule("disk", f"output is redirected to a raw device ({t})")
        reason = is_persistence_target(t)
        if reason:
            return Rule("persistence", reason)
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
    return _persistence_write_rule(argv, POSIX_WRITE_TOOLS, name)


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
    if name in {"new-itemproperty", "set-itemproperty"} and any(
        _is_persistence_reg(a) for a in argv[1:]
    ):
        return Rule("persistence", f"{name} modifies Run/RunOnce startup key")
    if name in {"new-scheduledtask", "register-scheduledjob"}:
        return Rule("persistence", f"{name} registers a scheduled task")
    return _persistence_write_rule(argv, PS_WRITE_TOOLS, name)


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
    return _persistence_write_rule(argv, CMD_WRITE_TOOLS, name)
