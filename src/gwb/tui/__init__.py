"""The textual user interface (design §5.11, Task 28).

Modules: the first-run :mod:`~gwb.tui.wizard`, the main screen in
:mod:`~gwb.tui.main`, the pure-``input()`` fallback in
:mod:`~gwb.tui.headless`, and the safe entry points in
:mod:`~gwb.tui.runner` that degrade any textual failure into the
headless flow instead of crashing.
"""
