"""Anvil CLI entry point: assemble command domains on one Typer app.

Command modules register themselves on the shared ``app`` at import time; the
import order below is the user-visible help/registration order.
"""
from __future__ import annotations

# Re-exported for tests and callers that use ``anvil_cli.main`` as the seam.
from .common import (  # noqa: F401
    AGENT_SLUG,
    DEFAULT_TASK,
    ENDPOINT,
    HELP_CTX,
    TOKEN,
    GuidedTyper,
    _call,
    _call_via_entry,
    _client,
    _emit,
    _exit_for,
    _fields_json,
    _headers,
    _read_text_file,
    _root,
    _server_hint,
    _show_version,
    _usage_error,
    app,
)
from .epilogs import KNOWLEDGE_ACTIONS  # noqa: F401

from . import upgrade_cmds  # noqa: F401,E402
from . import migrate_cmds  # noqa: F401,E402
from . import stuck_cmds  # noqa: F401,E402
from . import invariant_cmds  # noqa: F401,E402
from . import identity_cmds  # noqa: F401,E402
from . import rsi_cmds  # noqa: F401,E402
from . import runtime_cmds  # noqa: F401,E402
from . import task_cmds  # noqa: F401,E402
from . import memory_cmds  # noqa: F401,E402
from . import knowledge_cmds  # noqa: F401,E402
from . import reminder_cmds  # noqa: F401,E402
from . import workspace_cmds  # noqa: F401,E402
from . import role_cmds  # noqa: F401,E402
from . import poc_cmds  # noqa: F401,E402
from . import check_cmds  # noqa: F401,E402
from . import sandbox_cmds  # noqa: F401,E402
from . import job_cmds  # noqa: F401,E402
from . import action_cmds  # noqa: F401,E402
from . import inbox_cmds  # noqa: F401,E402
from . import subagent_cmds  # noqa: F401,E402
from . import workflow_cmds  # noqa: F401,E402
from . import template_cmds  # noqa: F401,E402
from . import step_cmds  # noqa: F401,E402
from . import lease_cmds  # noqa: F401,E402
from . import board_cmds  # noqa: F401,E402
from . import finding_cmds  # noqa: F401,E402

# Re-exported command used directly by tests.
from .identity_cmds import init_cmd  # noqa: F401,E402

if __name__ == "__main__":
    app()
