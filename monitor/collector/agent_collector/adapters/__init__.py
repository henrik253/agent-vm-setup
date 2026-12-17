"""One adapter per agent. An adapter knows where that agent keeps its session logs and
how to turn their lines into normalized records (see records.py).

The interface, used by runner.py:

  name                     the agent's name in the database, e.g. "claude-code"
  discover(home)           yields the log files that exist right now
  new_state(path)          the parser state for a file seen for the first time
  parse(records, state)    records: [(byte offset of the line, decoded JSON)]. Returns
                           a Batch and updates state. State is plain JSON data; the
                           runner saves it with the file's offset and hands it back.
  refresh(home, sessions)  optional: records that come from somewhere other than the
                           session logs (Codex keeps titles in an index file)
  refreshed(batch)         called after such a batch was stored
"""

from .claude import ClaudeAdapter
from .codex import CodexAdapter


def default_adapters() -> list:
    return [ClaudeAdapter(), CodexAdapter()]
