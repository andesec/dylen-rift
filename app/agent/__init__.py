"""Agent roles; import schemas and executors from their defining modules.

Schema imports must not eagerly load the executor, which uses the dispatcher.
"""

from __future__ import annotations

