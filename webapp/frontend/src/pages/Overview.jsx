import { Link } from "react-router-dom";

import { usePoll } from "../api.js";
import { ago, alertText } from "../format.js";
import { VestSigns } from "../signs.jsx";
import { ComplianceBadge, Empty, PageHead, Stale } from "../ui.jsx";

function headline(t, kits) {
  const onShift = kits.filter((k) => k.status === "in_use");
  const bad = onShift.filter((k) => k.compliance !== "COMPLIANT").length;
  if (kits.length === 0) return "No vests are registered yet.";
  if (onShift.length === 0) return "No vest is on shift right now.";
  if (bad === 0) return `All ${onShift.length} vests on shift are fully worn.`;
  return `${bad} of ${onShift.length} vests on shift ${bad === 1 ? "is" : "are"} not compliant.`;
}

function VestCard({ k, now }) {
  const open = k.alerts.length;
  return (
    <Link to={"/vest/" + k.vest_id} className={"vest-card" + (k.status === "in_use" && k.compliance !== "COMPLIANT" ? " is-bad" : "")}>
      <div className="vest-card-top">
        <div>
          <div className="vest-name">{k.label || "Vest " + k.vest_id}</div>
          <div className="vest-worker">
            {k.worker ? k.worker.name : k.status === "in_use" ? "On shift" : k.status === "spare" ? "Not assigned" : "In " + k.status}
          </div>
        </div>
        {k.status === "in_use" ? <ComplianceBadge value={k.compliance} /> : <span className="badge badge-idle">{k.status === "spare" ? "Spare" : k.status}</span>}
      </div>
      <VestSigns nodes={k.nodes} size={44} />
      <ul className="vest-alerts">
        {k.alerts.slice(0, 3).map((a) => <li key={a.id}>{alertText(a.key)}</li>)}
        {open > 3 && <li>{open - 3} more</li>}
      </ul>
      <div className="vest-foot">
        <span className={k.hub_online ? "hub-on" : "hub-off"}>{k.hub_online ? "Hub reporting" : "Hub silent"}</span>
        <span>last message {ago(k.last_message, now)}</span>
        {k.low_batt > 0 && <span className="warn-text">{k.low_batt} low {k.low_batt === 1 ? "battery" : "batteries"}</span>}
      </div>
    </Link>
  );
}

export default function OverviewPage() {
  const { data, error } = usePoll("overview", 1000);
  if (!data) return <><PageHead title="Site now" /><Stale error={error} /></>;
  const kits = [...data.kits].sort((a, b) =>
    (b.status === "in_use") - (a.status === "in_use") || (a.compliance === "COMPLIANT") - (b.compliance === "COMPLIANT") || a.vest_id - b.vest_id);
  const t = data.totals;
  return (
    <>
      <PageHead title="Site now" />
      <Stale error={error} />
      <p className="headline">{headline(t, data.kits)}</p>
      <p className="subline">
        {t.alerts} open {t.alerts === 1 ? "alert" : "alerts"}, {t.pending_penalties} {t.pending_penalties === 1 ? "penalty waits" : "penalties wait"} for a
        manager's decision. Updated every second.
      </p>
      {kits.length === 0 ? <Empty>Register a vest on the Admin page, then assign it to a worker.</Empty> : (
        <div className="vest-grid">{kits.map((k) => <VestCard key={k.vest_id} k={k} now={data.now} />)}</div>
      )}
    </>
  );
}
