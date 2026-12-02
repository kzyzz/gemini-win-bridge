"""Gemini-compatible schema sanitization (design §5.12).

Gemini CLI rejects JSON-Schema constructs it cannot represent, so every
``inputSchema`` is recursively cleaned before it reaches the wire:

- metadata keys (``title``, ``format``, ``examples``, ``$schema``,
  ``additionalProperties`` and anything under ``x-``) are dropped;
- ``$ref``/``$defs`` are inlined;
- ``anyOf``/``oneOf`` unions that contain a ``null`` branch lose it, and
  the affected property is dropped from ``required`` — a nullable field
  must not be mandatory;
- a union reduced to a single branch collapses to that branch, while
  unions that keep more than one branch stay unions (no guessing).
"""

from __future__ import annotations

_DROP = ("title", "format", "examples", "$schema", "additionalProperties")
_UNIONS = ("anyOf", "oneOf")


def _has_null(node) -> bool:
    return isinstance(node, dict) and any(b == {"type": "null"} for key in _UNIONS for b in node.get(key, []))


def sanitize(node, _defs=None):
    """Gemini-compatible schema: drop metadata keys, inline $ref/$defs, collapse null unions."""
    if isinstance(node, list):
        return [sanitize(x, _defs) for x in node]
    if not isinstance(node, dict):
        return node
    if isinstance(node.get("$defs"), dict):
        _defs = node["$defs"]
    props = node.get("properties")
    if isinstance(props, dict) and isinstance(node.get("required"), list):
        nullable = {k for k, v in props.items() if _has_null(v)}
        if nullable:
            node = {**node, "required": [r for r in node["required"] if r not in nullable]}
    out = {}
    for k, v in node.items():
        if k in _DROP or k.startswith("x-") or k == "$defs":
            continue
        if k in _UNIONS:
            branches = [sanitize(b, _defs) for b in v if b != {"type": "null"}]
            if len(branches) == 1:
                out.update(branches[0])
            elif branches:
                out[k] = branches
        elif k == "$ref" and isinstance(v, str) and "#/$defs/" in v and isinstance(_defs, dict):
            out.update(sanitize(_defs.get(v.split("/")[-1], {}), _defs))
        else:
            out[k] = sanitize(v, _defs)
    return out
