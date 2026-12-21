import { Updates, useRelease } from "./pages/Updates";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { NavLink, Route, Routes } from "react-router";
import { api, whenSignedOut } from "./api";
import { StatusMark } from "./components/Status";
import { useLiveConnection, type LiveState } from "./live";
import { Architecture } from "./pages/Architecture";
import { Feed } from "./pages/Feed";
import { Jobs } from "./pages/Jobs";
import { Login } from "./pages/Login";
import { Overview } from "./pages/Overview";
import { Screens } from "./pages/Screens";
import { SessionPage } from "./pages/SessionPage";
import { Sessions } from "./pages/Sessions";
import { Tools } from "./pages/Tools";
import { UsagePage } from "./pages/UsagePage";
import { Claims, Worklog } from "./pages/Worklog";
import { applyTheme, nextTheme, storedTheme, THEME_NAMES } from "./theme";

const PAGES = [
  { to: "/", label: "Overview", end: true },
  { to: "/feed", label: "Live feed" },
  { to: "/sessions", label: "Sessions" },
  { to: "/usage", label: "Usage" },
  { to: "/screens", label: "Screens" },
  { to: "/architecture", label: "Architecture" },
  { to: "/tools", label: "Tools" },
  { to: "/jobs", label: "Jobs" },
  { to: "/updates", label: "Updates" },
  { to: "/worklog", label: "Worklog" },
];

const LIVE: Record<LiveState, { state: "working" | "quiet" | "offline"; text: string; title: string }> = {
  connected: { state: "working", text: "Live", title: "Steps appear as they happen." },
  polling: { state: "quiet", text: "Refreshing", title: "The server cannot follow the database live. Pages refresh every few seconds." },
  connecting: { state: "quiet", text: "Connecting", title: "Opening the live connection." },
  reconnecting: { state: "offline", text: "Reconnecting", title: "The live connection dropped. What you see may be out of date." },
};

function Shell() {
  useRelease();
  const queries = useQueryClient();
  const live = useLiveConnection(true, queries);
  const [theme, setTheme] = useState(storedTheme);
  const sign = LIVE[live];

  const signOut = async () => {
    await api.logout().catch(() => undefined);
    queries.removeQueries({ predicate: (query) => query.queryKey[0] !== "me" });
    await queries.invalidateQueries({ queryKey: ["me"] });
  };

  return (
    <>
      <header className="bar">
        <div className="bar__inner">
          <NavLink to="/" className="bar__name">
            Agent monitor
          </NavLink>
          <nav className="bar__pages" aria-label="Pages">
            {PAGES.map((page) => (
              <NavLink key={page.to} to={page.to} end={page.end}>
                {page.label}
              </NavLink>
            ))}
          </nav>
          <div className="bar__tools">
            <span className="bar__live" title={sign.title} role="status">
              <StatusMark state={sign.state} />
              {sign.text}
            </span>
            <button
              type="button"
              className="quiet-button"
              title="Switch between the device's setting, light and dark"
              onClick={() => {
                const next = nextTheme(theme);
                applyTheme(next);
                setTheme(next);
              }}
            >
              Theme: {THEME_NAMES[theme]}
            </button>
            <button type="button" className="quiet-button" onClick={() => void signOut()}>
              Sign out
            </button>
          </div>
        </div>
      </header>
      <main className="page">
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/feed" element={<Feed />} />
          <Route path="/sessions" element={<Sessions />} />
          <Route path="/sessions/:id" element={<SessionPage />} />
          <Route path="/usage" element={<UsagePage />} />
          <Route path="/screens" element={<Screens />} />
          <Route path="/screens/:vm" element={<Screens />} />
          <Route path="/architecture" element={<Architecture />} />
          <Route path="/tools" element={<Tools />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/updates" element={<Updates />} />
          <Route path="/worklog" element={<Worklog />} />
          <Route path="/worklog/claims" element={<Claims />} />
          <Route
            path="*"
            element={
              <div className="empty">
                <h1>There is no such page</h1>
                <p>
                  <NavLink to="/">Go to the overview</NavLink>
                </p>
              </div>
            }
          />
        </Routes>
      </main>
    </>
  );
}

export function App() {
  const queries = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: Infinity, retry: false });

  useEffect(() => {
    // Any answer "login required" ends the session in this tab too.
    whenSignedOut(() => queries.setQueryData(["me"], (known: { authenticated: boolean; version: string } | undefined) => ({ version: known?.version ?? "", authenticated: false })));
  }, [queries]);

  if (me.isPending) return null;
  if (me.isError) {
    return (
      <main className="login">
        <div>
          <h1>Agent monitor</h1>
          <p className="login__problem">The monitor server does not answer.</p>
          <button type="button" className="button" onClick={() => void me.refetch()}>
            Try again
          </button>
        </div>
      </main>
    );
  }
  return me.data.authenticated ? <Shell /> : <Login />;
}
