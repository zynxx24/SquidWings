"""Self-recovery: name an error, then fix it alone when that is safe, or tell the agent exactly how.

An error from a tool, a shell command, a model provider, Telegram or the system is matched against a
catalog of known cases (``cases/*.yaml``, over 500). Each case says what went wrong and what fixes it,
and names one action:

* ``retry``   try again after a short pause (only when nothing can have happened twice, see engine);
* ``wait``    wait for the time the service asked for (retry-after), then try again;
* ``mkdir``   create the missing parent folder inside the workspace, then try again;
* ``worker``  restart the Go worker, then try again;
* ``hint``    the agent gets the cause and the fix and does it itself (install a package, fix a path...);
* ``ask``     only the user can fix it (a key, a payment, a password, a decision); the agent asks;
* ``stop``    nothing in this turn will fix it; the agent says so instead of looping.

Rules that do not bend: a model the user picked is never swapped, a shell command is never re-run by
the harness (it may have changed something before failing), nothing runs as root, at most two automatic
attempts per call.
"""

from brain.harness.recovery.engine import (
    ACTIONS,
    Case,
    Diagnosis,
    catalog,
    diagnose,
    journal,
    note_for_agent,
    recover_tool_call,
    stats,
)

__all__ = ["ACTIONS", "Case", "Diagnosis", "catalog", "diagnose", "journal", "note_for_agent", "recover_tool_call", "stats"]
