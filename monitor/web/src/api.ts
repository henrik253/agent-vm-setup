// What the monitor server sends, and the calls that fetch it.

export type State = "working" | "blocked" | "waiting" | "quiet" | "ended" | "offline";

export interface Status {
  state: State;
  label: string;
  since: string | null;
}

export interface Tokens {
  input: number;
  output: number;
  cache_read: number;
  cache_write: number;
  reasoning: number;
}

export interface Session {
  _id: string;
  vm: string;
  agent: string;
  session: string;
  parent?: string | null;
  title?: string | null;
  first_prompt?: string | null;
  last_prompt?: string | null;
  last_action?: string | null;
  last_message?: string | null;
  cwd?: string | null;
  git_branch?: string | null;
  model?: string | null;
  started_at?: string | null;
  last_event_at?: string | null;
  tokens?: Tokens | null;
  client_version?: string | null;
  subagent?: { type?: string; description?: string; tool_use_id?: string; nickname?: string } | null;
  status?: Status;
  subagents?: number;
  subagents_active?: number;
  turn_open?: boolean | null;
  pending_tool?: { name: string; since: string } | null;
}

export type Kind = "prompt" | "message" | "tool_call" | "tool_result" | "subagent" | "status" | "error";

export interface Step {
  _id: string;
  vm: string;
  agent: string;
  session: string;
  ts: string;
  seq: number;
  kind: Kind;
  summary?: string | null;
  body?: string | null;
  truncated?: boolean;
  tool?: { id?: string; name?: string | null; input?: string; is_error?: boolean } | null;
}

export interface Limit {
  used_percent: number;
  window_minutes?: number;
  resets_at?: string;
}

export interface Limits {
  ts?: string;
  plan?: string;
  primary?: Limit;
  secondary?: Limit;
}

export interface AgentOverview {
  agent: string;
  running: number;
  collected: boolean;
  sessions: Session[];
  spark: number[];
}

export interface VmOverview {
  vm: string;
  online: boolean;
  seen_at?: string | null;
  collector?: string | null;
  load?: number[] | null;
  mem?: { total_mb?: number; available_mb?: number } | null;
  limits: Record<string, Limits>;
  agents: AgentOverview[];
}

export interface Overview {
  now: string;
  live: boolean;
  vms: VmOverview[];
}

export interface Label {
  title?: string | null;
  parent?: string | null;
}

export interface UsageValues extends Tokens {
  requests: number;
}

export interface Usage {
  from: string;
  to: string;
  bucket: string;
  group: string;
  labels: Record<string, Label>;
  series: (UsageValues & { key: string })[];
  points: { t: string; values: Record<string, UsageValues> }[];
}

export interface UsageSession extends UsageValues {
  _id: string;
  vm: string;
  agent: string;
  fresh: number;
}

export interface ToolCall {
  _id: string;
  ts: string;
  vm: string;
  agent: string;
  session: string;
  summary?: string | null;
}

export interface Tool {
  name: string;
  title?: string;
  kind: "mcp" | "command" | string;
  /** "agents": in every Claude Code and Codex session; "jobs": only for scheduled jobs. */
  scope?: "agents" | "jobs" | string;
  command?: string;
  summary?: string;
  access?: string;
  agents?: string[];
  source?: string;
  /** Per VM: the agents that have it ("command" for a command, "jobs" for a jobs-only tool). */
  installed: Record<string, string[]>;
  usage: { vm: string; agent: string; calls: number; last: string }[];
  recent: ToolCall[];
  calls: number;
  last_used: string | null;
}

export interface Tools {
  now: string;
  since: string;
  problem: string | null;
  tools: Tool[];
  unlisted: { name: string; installed: Record<string, string[]> }[];
  reporting: string[];
}

export interface JobInVm {
  vm: string;
  online: boolean;
  scheduled: boolean;
  running: boolean;
  next_run: string | null;
  last_run: string | null;
  last_end: string | null;
  last_result: string | null;
  exit_status: number | null;
}

export interface Job {
  name: string;
  title?: string;
  agent: string;
  schedule: string;
  schedule_text?: string;
  timeout_minutes?: number;
  tools: string[];
  /** Every VM runs it, without choosing it. */
  everywhere?: boolean;
  /** A program that looks for work before an agent starts; without a prompt it is the whole job. */
  first?: string;
  prompt?: string;
  vms: JobInVm[];
  runs: Session[];
}

export interface Jobs {
  now: string;
  problem: string | null;
  jobs: Job[];
  unlisted: { name: string; vm: string }[];
  reporting: string[];
}

export interface Host {
  name: string;
  model: string | null;
  os: string;
  cpu: string | null;
  cpus: number | null;
  load: number[] | null;
  mem: { total_mb?: number | null; available_mb?: number | null };
  laptop: boolean;
}

export interface PlacedVm {
  vm: string;
  domain: string | null;
  /** "host": a VM on the machine of the dashboard; "separate": on some other machine. */
  on: "host" | "separate" | "unknown";
  /** Whether a collector in it reports to the database. */
  reports: boolean;
  state: string;
  cpus: number | null;
  memory_mb: number | null;
}

export interface Machines {
  now: string;
  host: Host;
  problem: string | null;
  vms: PlacedVm[];
  mongodb: string | null;
  databases: { name: string; collections: { name: string; count: number }[] }[];
}

export type Record_ = { _id: string; ts?: string; vm?: string; agent?: string; [field: string]: unknown };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly retryAfter?: number,
  ) {
    super(message);
  }
}

let onSignedOut: () => void = () => {};

/** Called whenever the server answers "login required": the session ended. */
export function whenSignedOut(handler: () => void): void {
  onSignedOut = handler;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { credentials: "same-origin", ...init });
  } catch {
    throw new ApiError("The monitor server does not answer.", 0);
  }
  if (response.ok) return (await response.json()) as T;
  let message = `The server answered ${response.status}.`;
  let retryAfter: number | undefined;
  try {
    const body = (await response.json()) as { error?: string; retry_after?: number };
    if (body.error) message = body.error;
    retryAfter = body.retry_after;
  } catch {
    // not JSON: keep the plain message
  }
  if (response.status === 401 && path !== "/api/login") onSignedOut();
  throw new ApiError(message, response.status, retryAfter);
}

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(name, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  me: () => call<{ authenticated: boolean; version: string }>("/api/me"),
  login: (password: string) =>
    call<{ authenticated: boolean }>("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    }),
  logout: () => call<{ authenticated: boolean }>("/api/logout", { method: "POST" }),

  overview: () => call<Overview>("/api/overview"),

  sessions: (params: { vm?: string; agent?: string; state?: string; q?: string; parent?: string; limit?: number; before?: string }) =>
    call<{ now: string; sessions: Session[]; more: boolean; next: string | null }>(`/api/sessions${query(params)}`),
  session: (id: string) =>
    call<{ now: string; session: Session; parent: Session | null; subagents: Session[] }>(
      `/api/sessions/${encodeURIComponent(id)}`,
    ),
  steps: (id: string, params: { after?: number; before?: number; limit?: number }) =>
    call<{ events: Step[]; more_before: boolean; more_after: boolean }>(
      `/api/sessions/${encodeURIComponent(id)}/events${query(params)}`,
    ),

  feed: (params: { vm?: string; agent?: string; kind?: string; before?: string; limit?: number }) =>
    call<{ events: Step[]; sessions: Record<string, Label>; more: boolean }>(`/api/events${query(params)}`),

  usage: (params: { from: string; to?: string; bucket?: string; group: string; tz: string; vm?: string; agent?: string }) =>
    call<Usage>(`/api/usage${query(params)}`),
  usageSessions: (params: { from: string; to: string; vm?: string; agent?: string; limit?: number }) =>
    call<{ from: string; to: string; sessions: UsageSession[]; labels: Record<string, Label> }>(
      `/api/usage/sessions${query(params)}`,
    ),

  machines: () => call<Machines>("/api/machines"),
  tools: () => call<Tools>("/api/tools"),
  jobs: () => call<Jobs>("/api/jobs"),

  worklog: (params: { q?: string; before?: string; limit?: number }) =>
    call<{ entries: Record_[]; more: boolean }>(`/api/worklog${query(params)}`),
  claims: (params: { q?: string }) => call<{ claims: Record_[]; more: boolean }>(`/api/claims${query(params)}`),
};

/** The name a session goes by: its title, or failing that what it was asked. */
export function sessionName(session: Pick<Session, "title" | "first_prompt" | "last_prompt" | "session"> | null | undefined): string {
  if (!session) return "";
  return session.title || session.first_prompt || session.last_prompt || `Session ${session.session.slice(0, 8)}`;
}

/** Tokens that were computed anew: everything except what came from the cache. */
export function fresh(values: Tokens | null | undefined): number {
  if (!values) return 0;
  return values.input + values.output + values.cache_write;
}
