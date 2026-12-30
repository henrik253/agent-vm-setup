# Tested releases

A push to main triggers the Tested release workflow. Branch protection and review of
workflow and installer changes are important because code merged into main runs as
the monitor user and the enrolled VM users. GitHub receives no SSH keys. The laptop
uses its existing authenticated gh CLI and previously verified SSH host keys.

## One-time installation

On the laptop, from the reviewed checkout, run the following as your normal user.
The first deployment replaces the live dashboard with the tested main build.
Commit any local dashboard features you want to keep visible before activating.

```bash
./scripts/install-updates.sh
systemctl --user status agent-updates.timer
journalctl --user -u agent-updates.service -n 50
```

The installer adds a systemd override and grants only the monitor restart command
through sudo. The user timer runs while your user manager is active. Enable user
lingering for unattended operation after logout if needed. Ensure gh can read Actions
artifacts in that environment. The timer checks one minute after the last run ends.

After normal VM setup, database and collector enrollment, run in each VM from
the updated checkout as the agent user.

```bash
./scripts/install-updates.sh vm
```

Finish existing sessions. Restart Claude Code and Codex and review the installed
hooks in both clients. Verify a test turn in each creates an active entry in
~/.local/state/agent-updates/gate.json and clears it on completion. When both
clients have working hooks, enable updates with the following command.

```bash
./scripts/install-updates.sh enable-vm
```

Unrecognized running Claude and Codex processes can hold an update until they
exit. A blocked turn stays pending. During a pending update new prompts are
rejected and scheduled invocations are skipped. They resume on the next trigger.
The pending lock expires if the coordinator stops refreshing it. No operating
system reboot, database migration, package provisioning or credential rotation
is performed. Re-run the respective installer for changes to the updater itself.
Use the normal setup scripts for new tools and provisioning changes.

## Recovery

Open Updates on the dashboard. Pause takes effect on the next check. Retry clears
a failed release and resumes updates. Rollback selects the previous successful
managed release and pauses future updates. The initial host deployment falls back
to the original working directory on a failed health check. A failed VM install
restores backed-up files and restarts services. Do not roll a VM
back past the release that brought `agent-vault start`: the memory tool before it does not
fit the rules and the start hook that later releases have written. When that release itself fails
in a VM and is taken back, `agent-vault` says there that its tool is older: run
`./setup-agent-vm.sh --memory` from the checkout. Inspect the coordinator journal
if recovery fails or SSH disconnects midway. Cached releases remain under
~/.local/state/agent-updates. Preserve current and previous releases.

To return to the original dashboard checkout, stop the timer, wait for any
running deployment to finish, then remove the dedicated override and restart.

```bash
systemctl --user disable --now agent-updates.timer
systemctl --user status agent-updates.service
sudo rm /etc/systemd/system/agent-monitor.service.d/releases.conf
sudo systemctl daemon-reload
sudo systemctl restart agent-monitor.service
sudo rm /etc/sudoers.d/agent-monitor-restart
```
