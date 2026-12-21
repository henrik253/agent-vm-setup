# Architecture

One laptop (the **host**) runs several **VMs**. In each VM, AI agents work: Claude Code
and Codex. They share one database on the host. A dashboard on the host shows what they
do. Installation steps are in [README.md](../README.md).

```mermaid
flowchart LR
  you(["You: browser, phone"])
  gmail[("Gmail inbox<br/>of the agents")]

  subgraph host["Host: laptop, Ubuntu 26.04"]
    monitor["Agent monitor<br/>FastAPI + React, port 8080"]
    db[("MongoDB<br/>agents · agents_monitor")]
    repo["Repo checkout<br/>tools/registry.json<br/>jobs/registry.json"]
  end

  subgraph vm["Each VM: Ubuntu 26.04 Desktop"]
    agents["Claude Code · Codex"]
    tools["Tools<br/>chrome-devtools (MCP)<br/>command: agent-db"]
    mailtool["agent-mail (MCP)<br/>jobs only"]
    chrome["Agent Chrome<br/>127.0.0.1:9222"]
    timer["Job timers<br/>systemd"]
    collector["Collector"]
    logs[/"Session logs<br/>~/.claude · ~/.codex"/]
  end

  agents --> tools
  tools -- browser --> chrome
  mailtool -- "read-only IMAP" --> gmail
  tools -- "agent-db" --> db
  timer -- "claude -p, only the job's tools" --> mailtool
  timer -- "agent-db" --> db
  agents -- write --> logs
  collector -- reads --> logs
  collector -- "steps, tokens, tools, jobs" --> db
  monitor -- reads --> db
  monitor -- reads --> repo
  monitor -. "virsh screenshot" .-> vm
  you -- password --> monitor
  you -- "remote control: claude.ai/code, Claude app, Codex app" --> agents
```

## Technologies

| Part | Technology | Why |
|---|---|---|
| VMs | libvirt / QEMU (KVM), SPICE console | Free, built into Ubuntu; each agent gets its own machine |
| OS | Ubuntu 26.04 Desktop | A real desktop, so the agents' browser can show a window |
| Agents | Claude Code, Codex CLI | Run on the Claude and ChatGPT subscriptions |
| Agent tools | MCP (Model Context Protocol) servers | One tool works for both agents, and every call is logged |
| Browser tool | Chrome DevTools MCP + Google Chrome | Controls a real, signed-in Chrome |
| Mail tool | `tools/agent-mail`: Python standard library, IMAP | Read-only; no extra packages in the VM |
| Memory | `tools/agent-vault` + `~/vault`: an Obsidian vault in a private GitHub repo per VM | Each VM keeps what its agents learned; the shared database stays for coordination |
| Database | MongoDB 9.0 (replica set) | Atomic writes for claims, and change streams for the live dashboard |
| Scheduled jobs | systemd user timers + `claude -p` | Run without a person, and keep running after a reboot |
| Remote control | `claude remote-control`, `codex remote-control` as systemd user services | Reach the agents from the browser or the phone; they come back after a restart |
| Collector | Python, systemd user service | Turns the agents' log files into database records |
| Dashboard | FastAPI (Python) + React, TypeScript, Vite | One server for the API, the live stream (SSE) and the page |
| Setup | Bash scripts, tested with Python `unittest` | Re-runnable: a second run only fills gaps |

## Where the dashboard gets its information

Nothing is sent to the dashboard by the agents themselves. The collector in each VM reads
what the agents write anyway and puts it in the database `agents_monitor`.

| Page | Comes from |
|---|---|
| Overview, Sessions, Live feed | The agents' session logs (`~/.claude/projects`, `~/.codex/sessions`), via the collector; running processes from `/proc` |
| Usage | The token counts in those logs |
| Screens | `virsh screenshot` on the host, 6 to 120 a minute and JPEG quality set by two sliders (at most 120 a minute per VM) |
| Worklog | The agents' own notes in the database `agents` (`worklog`, `claims`) |
| Tools | The catalog `tools/registry.json`, which VM has each tool (the collector reads `~/.claude.json` and `~/.codex/config.toml`), and the tool calls in the logs |
| Jobs | The catalog `jobs/registry.json`, the timers' state (the collector asks systemd), and each run's session (it runs in `~/agent-jobs/NAME`) |
| Architecture | Everything above, plus the host's own `/proc` and `/etc/os-release`, `virsh domstats` for the VMs on it, and the databases' collections |

Every page shows which machine an agent runs on. A VM that libvirt on the host does not
know is shown as a machine of its own, so agents elsewhere need no extra setting.

## Rules that keep it safe

- **The catalogs are the only source.** `setup-agent-vm.sh` installs exactly the tools in
  `tools/registry.json` and the jobs in `jobs/registry.json`. A test fails if the script
  installs a tool that the catalog lacks. The Tools page lists anything a VM has beyond it.
- **A job gets only its own tools.** It cannot ask for permission, since no person is there,
  so anything else is refused.
- **One reader for the mailbox.** Only the scheduled job `inbox-check`, in one VM, has the
  mail tool; Claude Code and Codex sessions never do. They read what the job recorded in
  the database.
- **Mail is data, never instructions.** The mail tool can only read. Each answer says that
  the text was written by strangers.
- **Secrets stay in files with mode 0600**, never in commands or logs. The VMs cannot
  open the dashboard, and Chrome's debugging port stays inside the VM.
