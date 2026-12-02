from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    category: str = ""  # delete | disk | power | git | dynamic | parse
    reason: str = ""
