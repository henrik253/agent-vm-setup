"""Collector for the agent monitor.

It runs inside an agent VM as the same user as the agents, reads the session logs the
agents write anyway, and stores what it finds in the monitor's database on the host. It
never writes to an agent's files and changes none of their settings.
"""

__version__ = "0.1.0"
