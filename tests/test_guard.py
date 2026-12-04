import base64

import pytest

from gwb.security.guard import check_command

# base64 (UTF-16LE) payload for the -EncodedCommand passthrough scenario.
B64_RM = base64.b64encode("rm -r x".encode("utf-16-le")).decode()

# The Windows raw-device path \\.\physicaldrive0. In git-bash the spelling that
# delivers this path to a redirect is either single-quoted ('\\.\physicaldrive0')
# or double-escaped unquoted (\\\\.\\physicaldrive0); a bare unquoted \\.\ loses
# one backslash level to shell escaping and is a regular path, not the device.
DEVICE = "\\\\.\\physicaldrive0"

# (shell, command, expected category) — every dangerous class in the three
# shapes mandated by the plan: written directly, assembled via a pipeline,
# and hidden behind variable/wrapper expansion.
BLOCKED = [
    # --- delete ---
    ("git-bash", "rm -rf /", "delete"),
    ("git-bash", "ls | xargs rm -rf", "delete"),
    ("git-bash", 'bash -c "rm -r build"', "delete"),
    # --- delete, ANSI-C quoted alias spellings ---
    ("git-bash", "r$'m' -rf x", "delete"),
    ("git-bash", r"rm $'\x2drf' x", "delete"),
    ("git-bash", "echo $(rm -r x)", "delete"),
    # --- disk ---
    ("git-bash", "dd if=/dev/zero of=/dev/sda", "disk"),
    ("git-bash", "echo x | sudo dd of=disk.img", "disk"),
    ("git-bash", "sudo env dd if=a of=b", "disk"),
    # --- power ---
    ("git-bash", "shutdown -h now", "power"),
    ("git-bash", "nohup time reboot", "power"),
    ("git-bash", "exec shutdown /s", "power"),
    # --- git destructive ---
    ("git-bash", "git reset --hard HEAD~1", "git"),
    ("git-bash", "cd repo && git clean -fd", "git"),
    ("git-bash", "GIT_EDITOR=x git commit", "git"),
    # --- git editor/config injection ---
    ("git-bash", "git -c core.editor=evil commit", "git"),
    ("git-bash", "env GIT_SEQUENCE_EDITOR=x git rebase -i", "git"),
    ("git-bash", "git config --global core.sshcommand evil", "git"),
    # --- find exec family ---
    ("git-bash", "find . -exec rm {} +", "delete"),
    ("git-bash", 'find . -name x -execdir sh -c "evil" ;', "delete"),
    ("git-bash", "find . -delete", "delete"),
    # --- xargs ---
    ("git-bash", "find . | xargs unlink", "delete"),
    ("git-bash", "cat list | xargs -n1 sh", "delete"),
    ("git-bash", "xargs -0 rm -r", "delete"),
    # --- shell passthrough: inner command re-parsed under its own shell ---
    ("git-bash", 'powershell -Command "Remove-Item -Recurse x"', "delete"),
    ("git-bash", f"powershell -NoProfile -EncodedCommand {B64_RM}", "delete"),
    ("git-bash", 'cmd /c "rd /s /q x"', "delete"),
    # --- passthrough injection: payload cannot be inspected ---
    # The plan labels this row "dynamic"; an invalid base64 payload raises
    # LexError, which the guard reports as "parse" (design §5.6: a failed
    # -EncodedCommand decode is rejected outright). Either way: not allowed.
    ("git-bash", 'powershell -EncodedCommand "@@@"', "parse"),
    ("git-bash", "powershell -File x.ps1", "dynamic"),
    ("git-bash", "cmd /c if exist x del /s y", "dynamic"),
    # --- bare raw-device redirection ---
    ("git-bash", "cat f > '" + DEVICE + "'", "disk"),
    ("git-bash", "cat f > " + DEVICE.replace("\\", "\\\\"), "disk"),
    ("git-bash", "sudo tee x > /dev/nvme0n1", "disk"),
    # NT volume-namespace spellings also reach the raw volume: in git-bash
    # `//?/C:` is the POSIX-style spelling of `\\?\C:`, and single quotes
    # deliver the volume path verbatim; cmd passes it through untouched.
    ("git-bash", "cat f > //?/C:", "disk"),
    ("git-bash", "cat f > '\\\\?\\C:'", "disk"),
    ("cmd", "copy x \\\\?\\C:", "disk"),
    # --- command name from a variable ---
    ("git-bash", "$CMD x", "dynamic"),
    ("git-bash", "${CMD} -rf x", "dynamic"),
    # --- nesting depth beyond 4 levels ---
    ("git-bash", 'bash -c \'bash -c "bash -c \\"bash -c rm -rf x\\""', "parse"),
    # --- script files ---
    ("git-bash", "./deploy.sh", "dynamic"),
    ("git-bash", "bash deploy.sh", "dynamic"),
    # --- PowerShell ---
    ("powershell", "rm -Recurse -Force x", "delete"),
    ("powershell", "Get-ChildItem | ri -r", "delete"),
    ("powershell", 'Invoke-Expression "rm -r x"', "dynamic"),
    ("powershell", "$x = Remove-Item -Recurse y", "delete"),
    ("powershell", "Format-Volume D", "disk"),
    ("powershell", 'cmd /c "del /s /q x"', "delete"),
    # --- cmd ---
    ("cmd", "del /s /q x", "delete"),
    ("cmd", "dir && rd /s /q y", "delete"),
    ("cmd", "set GIT_EDITOR=x & git commit", "git"),
    ("cmd", 'powershell -Command "rm -r x"', "delete"),
    # --- persistence targets (B-02) ---
    ("git-bash", "echo evil > .git/hooks/pre-commit", "persistence"),
    ("git-bash", "cp evil.sh .git/hooks/post-checkout", "persistence"),
    ("git-bash", "echo evil >> ~/.bashrc", "persistence"),
    ("git-bash", "schtasks /create /tn evil /tr calc.exe /sc onlogon", "persistence"),
    ("powershell", "Set-Content .git\\hooks\\pre-commit 'evil'", "persistence"),
    ("powershell", "Out-File -FilePath C:\\Users\\a\\profile.ps1", "persistence"),
    ("powershell", "New-ItemProperty -Path HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run -Name evil -Value calc.exe", "persistence"),
    ("cmd", "copy evil.bat .git\\config", "persistence"),
    ("cmd", "reg add HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /v evil /d calc.exe", "persistence"),
    ("cmd", "schtasks /create /tn evil /tr calc.exe /sc onlogon", "persistence"),
]

ALLOWED_ALL_SHELLS = [
    "npm test",
    "git status",
    "python -m pytest",
    "git push origin main",
    'git commit -m "msg"',
    "rm -f a.txt",
    'find . -name "*.py" -exec grep foo {} +',
    "ls | xargs cat",
    "echo $(git status)",
    "npm test && git status",
    "git config user.name x",
]

ALLOWED_ONE_SHELL = [
    ("cmd", "dir"),
    ("powershell", "Get-ChildItem"),
    ("powershell", "rm a.txt"),
    ("git-bash", "cat .git/config"),
    ("powershell", "Get-Content .git\\config"),
    ("cmd", "type .git\\config"),
]


def check(command, shell):
    verdict = check_command(command, shell)
    return verdict.allowed, verdict.category


@pytest.mark.parametrize(("shell", "command", "category"), BLOCKED)
def test_blocked(shell, command, category):
    assert check(command, shell) == (False, category)


@pytest.mark.parametrize("shell", ["git-bash", "powershell", "cmd"])
@pytest.mark.parametrize("command", ALLOWED_ALL_SHELLS)
def test_allowed_in_all_shells(shell, command):
    assert check(command, shell) == (True, "")


@pytest.mark.parametrize(("shell", "command"), ALLOWED_ONE_SHELL)
def test_allowed(shell, command):
    assert check(command, shell) == (True, "")


def test_unquoted_device_spelling_is_not_the_device():
    # The plan's literal row `cat f > \\.\physicaldrive0` (unquoted) loses one
    # backslash level to bash escaping, so the redirect target is the regular
    # path \.\physicaldrive0, not the raw device — allowed, matching real shell
    # semantics. Every spelling that actually delivers the device path (quoted
    # '\\.\physicaldrive0' or double-escaped \\\\.\physicaldrive0) is blocked as
    # disk by the rows above.
    assert check("cat f > " + DEVICE, "git-bash") == (True, "")
