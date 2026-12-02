import json


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def load(line: str | bytes) -> dict:
    return json.loads(line)
