import { Link, useParams } from "react-router-dom";

import { usePoll } from "../api.js";
import { ago, alertText, duration, exact, ITEM, STATE_WORDS, when } from "../format.js";
import { VestSigns } from "../signs.jsx";
import { Battery, ComplianceBadge, Empty, PageHead, Stale } from "../ui.jsx";

export default function VestPage() {
  const { vestId } = useParams();
  const { data: k, error } = usePoll("kits/" + vestId, 1000);
  if (!k) return <><PageHead title={"Vest " + vestId} /><Stale error={error} /></>;
  const openFor = k.open_mistake ? (new Date(k.now) - new Date(k.open_mistake.start)) / 1000 : null;
  return (
    <>
      <PageHead title={k.label || "Vest " + k.vest_id}>
        <Link to="/" className="button">Back to site</Link>
      </PageHead>
      <Stale error={error} />
      <div className="vest-hero">
        <div>
          <p className="vest-hero-who">{k.worker ? <>Worn by <strong>{k.worker.name}</strong> ({k.worker.employee_id}) since {when(k.worker.since)}</> : "Not assigned to a worker"}</p>
          <p className="muted">Vest id {k.vest_id}{k.site ? ", " + k.site : ""}. Hub {k.hub_online ? "reporting" : "silent"}, last message {ago(k.last_message, k.now)}.</p>
        </div>
        <ComplianceBadge value={k.compliance} />
      </div>
      <VestSigns nodes={k.nodes} size={84} labels />
      {k.open_mistake && (
        <p className={"mistake-bar" + (k.open_mistake.counted ? " counted" : "")}>
          Not fully worn for {duration(openFor)}; off now: {k.nodes.filter((n) => n.state === "NOT_WORN").map((n) => ITEM[n.node_id]).join(", ") || "none"}.{" "}
          {k.open_mistake.counted ? "Counted as a compliance mistake." : "Counts as a compliance mistake if it lasts longer than the limit."}
        </p>
      )}

      <section className="block">
        <h2>Items</h2>
        <table>
          <thead><tr><th>Item</th><th>State</th><th>Battery</th><th>Last seen</th><th>Notes</th></tr></thead>
          <tbody>
            {k.nodes.map((n) => (
              <tr key={n.node_id}>
                <td>{ITEM[n.node_id]}</td>
                <td className={"st-" + n.state.toLowerCase()}>{STATE_WORDS[n.state] || n.state}</td>
                <td><Battery value={n.battery} low={n.low_batt} /></td>
                <td title={exact(n.last_seen)}>{n.last_seen ? when(n.last_seen) : "never"}</td>
                <td className="muted">{[n.sensor_fault && "sensor fault", n.anomaly && "old counter received"].filter(Boolean).join(", ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <div className="two-col">
        <section className="block">
          <h2>Open alerts</h2>
          {k.alerts.length === 0 ? <Empty>No open alerts for this vest.</Empty> : (
            <ul className="alert-list">{k.alerts.map((a) => <li key={a.id}><strong>{alertText(a.key)}</strong><span>since {when(a.raised)}</span></li>)}</ul>
          )}
        </section>
        <section className="block">
          <h2>Equipment faults</h2>
          {k.faults.length === 0 ? <Empty>No equipment faults recorded.</Empty> : (
            <ul className="fault-list">{k.faults.slice(0, 8).map((f, i) => (
              <li key={i}><span>{when(f.time)}</span> {f.node ? ITEM[f.node] + ": " : ""}{f.kind.replace("HUB_FAULT:", "hub fault ").replace("_", " ").toLowerCase()}</li>
            ))}</ul>
          )}
        </section>
      </div>

      <section className="block">
        <h2>History</h2>
        <p className="muted">Newest first. Event time is when it happened on the vest (arrival minus the hub's buffering delay).</p>
        <div className="scroll">
          <table>
            <thead><tr><th>Event time</th><th>Item</th><th>What</th><th>State</th><th>Arrived</th></tr></thead>
            <tbody>
              {k.history.map((h) => (
                <tr key={h.hub_seq + "-" + h.arrival} className={h.type === "COMPLIANCE_RESTORED" ? "row-good" : undefined}>
                  <td title={exact(h.time)}>{exact(h.time).slice(11)}</td>
                  <td>{h.node ? ITEM[h.node] : ""}</td>
                  <td>{h.type.replaceAll("_", " ").toLowerCase()}</td>
                  <td className={"st-" + String(h.state).toLowerCase()}>{STATE_WORDS[h.state] || String(h.state).replaceAll("_", " ").toLowerCase()}</td>
                  <td className="muted" title={exact(h.arrival)}>{when(h.arrival)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
