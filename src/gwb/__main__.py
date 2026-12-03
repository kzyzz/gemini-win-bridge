"""``python -m gwb`` — the same entry point as the installed ``gwb`` script.

The e2e tests start the server through ``sys.executable -m gwb``, and a
frozen build re-execs itself the same way; this module is what that
invocation runs.  The ``--code-mode-worker`` shortcut is handled inside
:func:`gwb.cli.main`, before any argument parsing touches stdio.
"""

import sys

from gwb.cli import main

if __name__ == "__main__":
    sys.exit(main())
