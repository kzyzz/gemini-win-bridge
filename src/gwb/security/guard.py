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
