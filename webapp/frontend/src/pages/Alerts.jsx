import { useState } from "react";
import { Link } from "react-router-dom";

import { api, usePoll } from "../api.js";
import { alertText, duration, exact, when } from "../format.js";
import { Empty, PageHead, Stale } from "../ui.jsx";

function AckForm({ alert, done }) {
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  async function ack(e) {
    e.preventDefault();
    try {
      await api("alerts/" + alert.id + "/ack", { method: "POST", body: { note } });
      done();
    } catch (ex) { setErr(ex.message); }
  }
  return (
    <form className="inline-form" onSubmit={ack}>
      <input placeholder="What was done (optional)" value={note} onChange={(e) => setNote(e.target.value)} aria-label="Note" />
      <button>Acknowledge</button>
      {err && <span className="error">{err}</span>}
    </form>
  );
}

export default function AlertsPage() {
  const active = usePoll("alerts?active=1", 1000);
  const all = usePoll("alerts", 5000);
  const past = all.data ? all.data.alerts.filter((a) => a.cleared).slice(0, 100) : [];
  return (
    <>
      <PageHead title="Alerts" />
      <Stale error={active.error} />
      <section className="block">
        <h2>Open now</h2>
        {active.data && (active.data.alerts.length === 0 ? <Empty>No open alerts. New ones appear here within a second.</Empty> : (
          <ul className="alert-rows">
            {active.data.alerts.map((a) => (
              <li key={a.id} className={a.ack_at ? "acked" : ""}>
                <div>
                  <strong>{alertText(a.key)}</strong>
                  <div className="muted"><Link to={"/vest/" + a.vest_id}>Vest {a.vest_id}</Link>, since {when(a.raised)}</div>
                </div>
                {a.ack_at ? <div className="muted">Acknowledged by {a.ack_by} at {when(a.ack_at)}{a.ack_note ? ": " + a.ack_note : ""}</div>
                  : <AckForm alert={a} done={active.reload} />}
              </li>
            ))}
          </ul>
        ))}
      </section>
      <section className="block">
        <h2>Cleared</h2>
        {past.length === 0 ? <Empty>No cleared alerts yet.</Empty> : (
          <table>
            <thead><tr><th>Alert</th><th>Vest</th><th>Raised</th><th>Lasted</th><th>Acknowledged</th></tr></thead>
            <tbody>
              {past.map((a) => (
                <tr key={a.id}>
                  <td>{alertText(a.key)}</td>
                  <td>{a.vest_id}</td>
                  <td title={exact(a.raised)}>{when(a.raised)}</td>
                  <td>{duration((new Date(a.cleared) - new Date(a.raised)) / 1000)}</td>
                  <td className="muted">{a.ack_by ? a.ack_by + (a.ack_note ? ": " + a.ack_note : "") : "no"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
