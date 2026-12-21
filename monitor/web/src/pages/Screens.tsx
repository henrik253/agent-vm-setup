import { Link, NavLink, useParams } from "react-router";
import { agentState, ByMachine, useMachines, VmIcon, vmStyle, whereRuns } from "../components/Machine";
import { Screen } from "../components/Screen";
import { StatusMark } from "../components/Status";
import {
  QUALITY_MAX,
  QUALITY_MIN,
  QUALITY_STEP,
  RATES,
  intervalText,
  useScreenSettings,
  type ScreenSettings,
} from "../screenSettings";
import type { VmOverview } from "../api";
import { agentName } from "../format";
import { useOverview } from "./Overview";

/** Which agents share this desktop, and what each is doing. */
function ScreenAgents({ vm }: { vm: VmOverview }) {
  return (
    <span className="screens__agents">
      {vm.agents.map((agent) => {
        const now = agentState(agent, vm.online);
        return (
          <span key={agent.agent}>
            <StatusMark state={now.state} /> {agentName(agent.agent)}: {now.text}
          </span>
        );
      })}
    </span>
  );
}

/** Two sliders: pictures per minute and JPEG quality. */
function ScreenControls({ settings, update }: { settings: ScreenSettings; update: (next: Partial<ScreenSettings>) => void }) {
  const rateIndex = Math.max(0, RATES.indexOf(settings.perMinute as (typeof RATES)[number]));
  return (
    <div className="screen-controls">
      <label>
        <span>
          Updates <strong>{settings.perMinute} / min</strong> ({intervalText(settings.perMinute)})
        </span>
        <input
          type="range"
          min={0}
          max={RATES.length - 1}
          step={1}
          value={rateIndex}
          onChange={(event) => update({ perMinute: RATES[Number(event.target.value)] })}
        />
      </label>
      <label>
        <span>
          Quality <strong>{settings.quality}</strong> (JPEG, {QUALITY_MIN}–{QUALITY_MAX})
        </span>
        <input
          type="range"
          min={QUALITY_MIN}
          max={QUALITY_MAX}
          step={QUALITY_STEP}
          value={settings.quality}
          onChange={(event) => update({ quality: Number(event.target.value) })}
        />
      </label>
    </div>
  );
}

/** All desktops side by side, or one of them large. */
export function Screens() {
  const { vm } = useParams();
  const overview = useOverview();
  const machines = useMachines().data;
  const [settings, update] = useScreenSettings();
  const every = 60_000 / settings.perMinute;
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
          <div>
            <h1>{vm}</h1>
            <p>{whereRuns(machines?.vms.find((entry) => entry.vm === vm), machines)}</p>
          </div>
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
        <ScreenControls settings={settings} update={update} />
        <div className="screen-large vm-box vm-box--screen" style={vmStyle(vm)}>
          <Screen vm={vm} width={1920} every={every} quality={settings.quality} stats />
          <span className="screens__name">
            <VmIcon /> {vm}
          </span>
          {vms.filter((entry) => entry.vm === vm).map((entry) => (
            <ScreenAgents key={entry.vm} vm={entry} />
          ))}
        </div>
        <p className="panel__note">
          New pictures only while this page is open and visible. The server takes at most {RATES[RATES.length - 1]} a
          minute per VM, however many pages ask.
        </p>
      </>
    );
  }

  return (
    <>
      <header className="lead">
        <h1>Screens</h1>
      </header>
      <ScreenControls settings={settings} update={update} />
      <ByMachine
        vms={vms}
        render={(group) => (
          <div className="screens">
            {group.map((entry) => (
              <Link key={entry.vm} className="screens__one vm-box vm-box--screen" style={vmStyle(entry.vm)} to={`/screens/${encodeURIComponent(entry.vm)}`}>
                <Screen vm={entry.vm} width={960} every={every} quality={settings.quality} stats />
                <span className="screens__name">
                  <VmIcon />
                  {entry.vm}
                  {!entry.online && <span>collector offline</span>}
                </span>
                <ScreenAgents vm={entry} />
              </Link>
            ))}
          </div>
        )}
      />
    </>
  );
}
