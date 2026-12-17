"""The agent monitor's server.

It runs on the host next to the shared MongoDB, reads what the collectors in the VMs
stored there, takes screenshots of the VMs through libvirt, and serves the web
application. It only reads: nothing here can send anything to an agent.
"""

__version__ = "0.1.0"
