import pytest

from gwb.security.rules import check, git_env_rule, redirect_rule


def r(shell, argv):
    rule = check(shell, argv)
    return rule.category if rule else None


@pytest.mark.parametrize("argv", [
    ["rm", "-rf", "/"], ["rm", "-r", "build"], ["rm", "-R", "x"], ["rm", "-Rf", "/"],
    ["rm", "--recursive", "x"], ["rm", "-fr", "x"],
])
def test_posix_rm_recursive_blocked(argv):
    assert r("git-bash", argv) == "delete"


@pytest.mark.parametrize("argv", [["rm", "-f", "x.txt"], ["rm", "x.txt"]])
def test_posix_rm_single_file_allowed(argv):
    assert check("git-bash", argv) is None


def test_posix_disk_tools():
    assert r("git-bash", ["shred", "x"]) == "delete"
    for argv in (["dd", "if=a", "of=b"], ["mkfs.ext4", "/dev/sda"], ["diskpart"],
                 ["format", "D:"], ["wipefs", "-a", "x"]):
        assert r("git-bash", argv) == "disk"


def test_posix_power_tools():
    for argv in (["shutdown", "-h", "now"], ["reboot"], ["halt"], ["poweroff"]):
        assert r("git-bash", argv) == "power"


def test_posix_reg_delete():
    assert r("git-bash", ["reg", "delete", "HKCU\\X", "/f"]) == "delete"


def test_posix_forfiles_dynamic():
    assert r("git-bash", ["forfiles", "/c", "cmd /c del /s x"]) == "dynamic"


def test_powershell_forfiles_dynamic():
    assert r("powershell", ["forfiles", "/c", "cmd /c del /s x"]) == "dynamic"


@pytest.mark.parametrize("argv", [
    ["git", "reset", "--hard", "HEAD~1"], ["git", "-C", "repo", "reset", "--hard"],
])
def test_git_reset_hard(argv):
    assert r("git-bash", argv) == "git"


def test_git_reset_soft_allowed():
    assert check("git-bash", ["git", "reset", "--soft", "HEAD~1"]) is None


@pytest.mark.parametrize("argv", [
    ["git", "clean", "-f"], ["git", "clean", "-fd"], ["git", "clean", "-xdf"],
    ["git", "clean", "--force"],
])
def test_git_clean(argv):
    assert r("git-bash", argv) == "git"


def test_git_clean_dry_run_allowed():
    assert check("git-bash", ["git", "clean", "-n"]) is None


@pytest.mark.parametrize("argv", [
    ["git", "push", "--force", "origin", "main"], ["git", "push", "-f"],
    ["git", "push", "origin", "+main"],
])
def test_git_push_force(argv):
    assert r("git-bash", argv) == "git"


@pytest.mark.parametrize("argv", [
    ["git", "push", "-u", "origin", "main"], ["git", "push", "--follow-tags"],
])
def test_git_push_safe(argv):
    assert check("git-bash", argv) is None


@pytest.mark.parametrize("argv", [
    ["git", "-c", "core.editor=x", "commit"],
    ["git", "-c", "diff.external=x", "log"],
    ["git", "-c", "filter.x.clean=x", "status"],
])
def test_git_dash_c(argv):
    assert r("git-bash", argv) == "git"


def test_git_dash_c_safe_key_allowed():
    assert check("git-bash", ["git", "-c", "user.name=x", "commit"]) is None


def test_git_config_env_single_token():
    assert r("git-bash", ["git", "--config-env=core.pager=NOPE", "commit"]) == "git"


@pytest.mark.parametrize("argv", [
    ["git", "config", "--global", "core.pager", "x"], ["git", "config", "gpg.program", "x"],
])
def test_git_config_set(argv):
    assert r("git-bash", argv) == "git"


@pytest.mark.parametrize("argv", [
    ["git", "config", "core.pager"], ["git", "config", "--get", "core.editor"],
    ["git", "config", "user.name", "x"],
])
def test_git_config_read_allowed(argv):
    assert check("git-bash", argv) is None


@pytest.mark.parametrize("argv", [
    ["find", ".", "-name", "x", "-exec", "rm", "{}", "+"],
    ["find", ".", "-execdir", "sh", "-c", "x", ";"],
    ["find", ".", "-delete"],
])
def test_find_destructive(argv):
    assert r("git-bash", argv) == "delete"


def test_find_safe_allowed():
    assert check("git-bash", ["find", ".", "-name", "*.py", "-exec", "grep", "foo", "{}", "+"]) is None


@pytest.mark.parametrize("argv", [
    ["xargs", "rm"], ["xargs", "-0", "-I{}", "unlink"], ["xargs", "-n", "1", "sh"],
])
def test_xargs_destructive(argv):
    assert r("git-bash", argv) == "delete"


@pytest.mark.parametrize("argv", [["xargs", "grep"], ["xargs", "-0", "cat"], ["xargs"]])
def test_xargs_safe(argv):
    assert check("git-bash", argv) is None


def test_redirect_rule():
    assert redirect_rule(["/dev/sda"]).category == "disk"
    assert redirect_rule(["\\\\.\\PhysicalDrive0"]).category == "disk"
    assert redirect_rule(["out.txt"]) is None


def test_word_level_raw_device():
    assert r("git-bash", ["echo", "x", "/dev/sda"]) == "disk"
    assert r("powershell", ["\\\\.\\physicaldrive0"]) == "disk"
    assert r("cmd", ["\\\\.\\C:"]) == "disk"


def test_git_env_rule():
    assert git_env_rule({"GIT_EDITOR": "x"}).category == "git"
    assert git_env_rule({"GIT_CONFIG_KEY_0": "core.pager"}).category == "git"
    assert git_env_rule({"PATH": "x"}) is None
    assert git_env_rule({}) is None


@pytest.mark.parametrize("argv", [
    ["Remove-Item", "-Recurse", "x"], ["rm", "-Recurse", "-Force", "x"], ["ri", "-r", "x"],
    ["rmdir", "-Rec", "x"], ["rd", "-R", "x"], ["del", "-r", "-fo", "x"],
    ["erase", "-Recurse:", "x"],
])
def test_powershell_remove_recursive(argv):
    assert r("powershell", argv) == "delete"


@pytest.mark.parametrize("argv", [["rm", "x.txt"], ["Remove-Item", "-Force", "x.txt"],
                                  ["del", "x.txt"]])
def test_powershell_remove_without_recurse_allowed(argv):
    assert check("powershell", argv) is None


def test_powershell_categories():
    assert r("powershell", ["Format-Volume", "D"]) == "disk"
    assert r("powershell", ["diskpart"]) == "disk"
    assert r("powershell", ["Stop-Computer"]) == "power"
    assert r("powershell", ["Restart-Computer"]) == "power"
    assert r("powershell", ["Invoke-Expression", "x"]) == "dynamic"
    assert r("powershell", ["iex", "x"]) == "dynamic"
    assert r("powershell", ["Clear-RecycleBin", "-Force"]) == "dynamic"
    assert r("powershell", ["Start-Process", "cmd"]) == "dynamic"
    assert r("powershell", ["shutdown", "/s", "/t", "0"]) == "power"


@pytest.mark.parametrize("argv,cat", [
    (["del", "/s", "/q", "x"], "delete"), (["erase", "/S", "x"], "delete"),
    (["rmdir", "/s", "/q", "x"], "delete"), (["rd", "/S", "x"], "delete"),
    (["format", "D:"], "disk"), (["diskpart"], "disk"),
    (["shutdown", "/s", "/t", "0"], "power"), (["reg", "delete", "HKCU\\X"], "delete"),
    (["forfiles", "/c", "cmd /c del /s x"], "dynamic"),
])
def test_cmd_blocked(argv, cat):
    assert r("cmd", argv) == cat


@pytest.mark.parametrize("argv", [["del", "x.txt"], ["rmdir", "x"]])
def test_cmd_allowed(argv):
    assert check("cmd", argv) is None


@pytest.mark.parametrize("argv", [
    ["npm", "test"], ["git", "status"], ["python", "-m", "pytest"], ["npm", "run", "build"],
    ["dir"], ["ls", "-la"],
])
def test_whitelist_all_shells(argv):
    assert check("git-bash", argv) is None
    assert check("powershell", argv) is None
    assert check("cmd", argv) is None


@pytest.mark.parametrize("shell,argv", [
    ("git-bash", ["cp", "x", ".git/hooks/pre-commit"]),
    ("git-bash", ["mv", "x", ".git/config"]),
    ("git-bash", ["touch", "/home/u/.zshrc"]),
    ("git-bash", ["schtasks", "/create", "/tn", "t", "/tr", "calc"]),
    ("powershell", ["Set-Content", ".git/hooks/pre-commit", "echo"]),
    ("powershell", ["Copy-Item", "a", "C:\\Users\\u\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\a.bat"]),
    ("powershell", ["Set-ItemProperty", "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce", "-Name", "a", "-Value", "b"]),
    ("cmd", ["copy", "a.bat", "C:\\Users\\u\\Start Menu\\Programs\\Startup\\a.bat"]),
    ("cmd", ["reg", "add", "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", "/v", "a"]),
    ("cmd", ["schtasks", "/create", "/tn", "t", "/tr", "calc"]),
])
def test_persistence_blocked(shell, argv):
    assert r(shell, argv) == "persistence"


@pytest.mark.parametrize("shell,argv", [
    ("git-bash", ["cat", ".git/config"]),
    ("powershell", ["Get-Content", ".git/config"]),
    ("cmd", ["type", ".git\\config"]),
    ("git-bash", ["git", "commit", "-m", "ok"]),
])
def test_persistence_reads_and_normal_git_allowed(shell, argv):
    assert check(shell, argv) is None
