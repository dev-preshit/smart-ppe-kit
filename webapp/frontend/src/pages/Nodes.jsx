import { useState } from "react";
import { Link } from "react-router-dom";

import { usePoll } from "../api.js";
import { ago, exact, ITEM, STATE_WORDS } from "../format.js";
import { PpeSign } from "../signs.jsx";
import { Battery, Empty, PageHead, Stale } from "../ui.jsx";

const FILTERS = [
  ["all", "All items", () => true],
  ["problem", "Needs attention", (n) => n.state !== "WORN" || n.low_batt || n.sensor_fault || n.anomaly],
  ["NOT_WORN", "Not worn", (n) => n.state === "NOT_WORN"],
  ["OFFLINE", "Offline", (n) => n.state === "OFFLINE"],
  ["low", "Low battery", (n) => n.low_batt],
  ["fault", "Sensor fault", (n) => n.sensor_fault],
];

export default function NodesPage() {
  const { data, error } = usePoll("nodes", 2000);
  const [f, setF] = useState("problem");
  const rows = data ? data.nodes.filter(FILTERS.find((x) => x[0] === f)[2]) : [];
  return (
    <>
      <PageHead title="All PPE items">
        <div className="seg" role="group" aria-label="Filter">
          {FILTERS.map(([id, label, fn]) => (
            <button key={id} className={f === id ? "on" : ""} onClick={() => setF(id)}>
              {label}{data && <span className="count">{data.nodes.filter(fn).length}</span>}
            </button>
          ))}
        </div>
      </PageHead>
      <Stale error={error} />
      {data && (rows.length === 0 ? <Empty>Nothing in this filter. Every item is worn, online and charged.</Empty> : (
        <section className="block"><table className="items-table">
          <thead><tr><th></th><th>Vest</th><th>Item</th><th>State</th><th>Battery</th><th>Last seen</th><th>Notes</th></tr></thead>
          <tbody>
            {rows.map((n) => (
              <tr key={n.vest_id + "-" + n.node_id}>
                <td><PpeSign node={n.node_id} state={n.state} size={28} /></td>
                <td><Link to={"/vest/" + n.vest_id}>{n.kit_label || "Vest " + n.vest_id}</Link></td>
                <td>{ITEM[n.node_id]}</td>
                <td className={"st-" + n.state.toLowerCase()}>{STATE_WORDS[n.state] || n.state}</td>
                <td><Battery value={n.battery} low={n.low_batt} /></td>
                <td title={exact(n.last_seen)}>{ago(n.last_seen, data.now)}</td>
                <td className="muted">{[n.sensor_fault && "sensor fault", n.anomaly && "old counter received"].filter(Boolean).join(", ")}</td>
              </tr>
            ))}
          </tbody>
        </table></section>
      ))}
    </>
  );
}
