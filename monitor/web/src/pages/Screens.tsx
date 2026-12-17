import { Link, NavLink, useParams } from "react-router";
import { Screen } from "../components/Screen";
import { StatusMark } from "../components/Status";
import { useOverview } from "./Overview";

/** All desktops side by side, or one of them large. */
export function Screens() {
  const { vm } = useParams();
  const overview = useOverview();
  if (overview.isPending) return <p className="hint">Loading…</p>;
  if (overview.isError) return <p className="hint hint--problem">{overview.error.message}</p>;
  const vms = overview.data.vms;

  if (vms.length === 0) {
    return (
      <div className="empty">
        <h1>No VM reports yet</h1>
        <p>A VM's screen can be shown once its collector runs.</p>
      </div>
    );
  }

  if (vm) {
    return (
      <>
        <header className="lead lead--row">
          <h1>{vm}</h1>
          <nav className="segments" aria-label="Which screen">
            <NavLink to="/screens" end>
              All
            </NavLink>
            {vms.map((entry) => (
              <NavLink key={entry.vm} to={`/screens/${encodeURIComponent(entry.vm)}`}>
                {entry.vm}
              </NavLink>
            ))}
          </nav>
        </header>
        <div className="screen-large">
          <Screen vm={vm} width={1920} every={2000} />
        </div>
        <p className="panel__note">A new picture every two seconds, for as long as this page is open and visible.</p>
      </>
    );
  }

  return (
    <>
      <header className="lead">
        <h1>Screens</h1>
      </header>
      <div className="screens">
        {vms.map((entry) => (
          <Link key={entry.vm} className="screens__one" to={`/screens/${encodeURIComponent(entry.vm)}`}>
            <Screen vm={entry.vm} width={960} every={3000} />
            <span className="screens__name">
              {!entry.online && <StatusMark state="offline" />}
              {entry.vm}
              {!entry.online && <span>collector offline</span>}
            </span>
          </Link>
        ))}
      </div>
    </>
  );
}
