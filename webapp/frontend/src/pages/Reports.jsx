import { useEffect, useState } from "react";

import { api } from "../api.js";
import { exact } from "../format.js";
import { Empty, PageHead } from "../ui.jsx";

const iso = (d) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");

export default function ReportsPage() {
  const today = new Date();
  const [from, setFrom] = useState(iso(new Date(today.getFullYear(), today.getMonth(), 1)));
  const [to, setTo] = useState(iso(today));
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");

  async function load() {
    try {
      setData(await api(`report?from=${from}&to=${to}`));
      setErr("");
    } catch (ex) { setErr(ex.message); }
  }
  useEffect(() => { load(); }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  const faultText = (f) => Object.entries(f).map(([k, n]) => `${k.replace("HUB_FAULT:", "hub ").replace("_", " ").toLowerCase()} ${n}`).join(", ") || "none";
  return (
    <>
      <PageHead title="Compliance report">
        <form className="inline-form noprint" onSubmit={(e) => { e.preventDefault(); load(); }}>
          <label>From<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label>To<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          <button>Show report</button>
          <a className="button" href={`/api/report?from=${from}&to=${to}&export=csv`}>Download CSV</a>
          <button type="button" onClick={() => window.print()}>Print</button>
        </form>
      </PageHead>
      {err && <p className="error">{err}</p>}
      {data && (
        <>
          <p className="subline">
            {from} to {to}, generated {exact(data.generated).slice(0, 19)}. Compliance % is the share of assigned time
            without a counted mistake. Waived mistakes are not counted.
          </p>
          <section className="block">
            <h2>Workers</h2>
            {data.workers.length === 0 ? <Empty>No workers in this period.</Empty> : (
              <table>
                <thead><tr><th>Worker</th><th>Id</th><th className="right">Shifts</th><th className="right">Hours</th><th className="right">Compliance</th>
                  <th className="right">Mistakes</th><th className="right">Warnings</th><th className="right">Penalties</th><th className="right">Rewards</th><th className="right">Points</th></tr></thead>
                <tbody>
                  {data.workers.map((w) => (
                    <tr key={w.employee_id}>
                      <td>{w.name}</td><td>{w.employee_id}</td>
                      <td className="right">{w.shifts}</td><td className="right">{w.hours}</td>
                      <td className="right">{w.compliance_pct == null ? "–" : w.compliance_pct + " %"}</td>
                      <td className="right">{w.mistakes}</td><td className="right">{w.warnings}</td>
                      <td className="right">{w.penalties_confirmed}{w.penalties_pending ? ` (+${w.penalties_pending} pending)` : ""}</td>
                      <td className="right">{w.rewards}</td>
                      <td className="right">{w.points > 0 ? "+" + w.points : w.points}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
          <section className="block">
            <h2>Vests</h2>
            <table>
              <thead><tr><th>Vest</th><th>Site</th><th>Status</th><th className="right">Messages</th><th className="right">Alerts</th><th>Equipment faults</th></tr></thead>
              <tbody>
                {data.kits.map((k) => (
                  <tr key={k.vest_id}>
                    <td>{k.label || "Vest " + k.vest_id}</td><td>{k.site}</td><td>{k.status.replace("_", " ")}</td>
                    <td className="right">{k.messages}</td><td className="right">{k.alerts}</td><td>{faultText(k.faults)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </>
      )}
    </>
  );
}
