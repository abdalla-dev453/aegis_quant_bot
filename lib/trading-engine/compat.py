"""Python version compatibility guard.

Fails immediately with a clear message when the interpreter is outside the
supported range. pandas_ta (used by strategy.py) requires Python < 3.14,
so importing this project under Python 3.14+ crashes at import time rather
than at first use.

Supported: Python 3.10 – 3.13, preferably 3.12.
"""

from __future__ import annotations

import sys

MIN_PYTHON = (3, 10)
MAX_PYTHON = (3, 13)
RECOMMENDED_PYTHON = "3.12"


def assert_supported_python() -> None:
    """Raise RuntimeError if the running Python is outside the supported range."""
    version = sys.version_info[:2]
    if not (MIN_PYTHON <= version <= MAX_PYTHON):
        raise RuntimeError(
            "Unsupported Python {major}.{minor} for Aegis Quant trading engine. "
            "Required: Python {min_major}.{min_minor}–{max_major}.{max_minor} "
            "(preferably {recommended}). pandas_ta, used by strategy.py, is not "
            "compatible with Python 3.14+. "
            "Create a virtual environment with a compatible interpreter before "
            "running tests or the service.".format(
                major=version[0],
                minor=version[1],
                min_major=MIN_PYTHON[0],
                min_minor=MIN_PYTHON[1],
                max_major=MAX_PYTHON[0],
                max_minor=MAX_PYTHON[1],
                recommended=RECOMMENDED_PYTHON,
            )
        )


# Run the check at import time so any module that imports compat fails fast
# before pandas_ta / strategy.py can be loaded.
assert_supported_python()
