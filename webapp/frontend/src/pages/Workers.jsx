import { useState } from "react";

import { api, usePoll } from "../api.js";
import { can, useAuth } from "../auth.js";
import { duration, ITEM, when } from "../format.js";
import { Empty, PageHead, Stale } from "../ui.jsx";

function Decide({ p, done }) {
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  async function go(action) {
    if (action === "waive" && !note.trim()) { setErr("Write why it is waived, for example a sensor fault."); return; }
    try {
      await api("points/" + p.id + "/decide", { method: "POST", body: { action, note } });
      done();
    } catch (ex) { setErr(ex.message); }
  }
  return (
    <div className="decide">
      <input placeholder="Reason (needed to waive)" value={note} onChange={(e) => setNote(e.target.value)} aria-label="Reason" />
      <button className="danger" onClick={() => go("confirm")}>Confirm {Math.abs(p.points)} points</button>
      <button onClick={() => go("waive")}>Waive</button>
      {err && <span className="error">{err}</span>}
    </div>
  );
}

function AddWorker({ done }) {
  const [f, setF] = useState({ employee_id: "", name: "", site: "" });
  const [err, setErr] = useState("");
  async function add(e) {
    e.preventDefault();
    try {
      await api("workers", { method: "POST", body: f });
      setF({ employee_id: "", name: "", site: "" });
      setErr("");
      done();
    } catch (ex) { setErr(ex.message); }
  }
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  return (
    <form className="inline-form" onSubmit={add}>
      <input placeholder="Employee id" value={f.employee_id} onChange={set("employee_id")} aria-label="Employee id" />
      <input placeholder="Full name" value={f.name} onChange={set("name")} aria-label="Full name" />
      <input placeholder="Site" value={f.site} onChange={set("site")} aria-label="Site" />
      <button disabled={!f.employee_id || !f.name}>Add worker</button>
      {err && <span className="error">{err}</span>}
    </form>
  );
}

function Mistakes({ n, of }) {
  return (
    <span className="tally" title={`${n} compliance mistakes this month; the first ${of} are warnings`}>
      {Array.from({ length: Math.max(of, n) }, (_, i) => (
        <span key={i} className={"tick" + (i < n ? (i < of ? " warn" : " pen") : "")} />
      ))}
      <span className="tally-n">{n}</span>
    </span>
  );
}

export default function WorkersPage() {
  const { me } = useAuth();
  const write = can(me.role, "admin", "manager");
  const workers = usePoll("workers", 3000);
  const pending = usePoll("points?status=pending", 3000);
  const recent = usePoll("points", 3000);
  const reload = () => { workers.reload(); pending.reload(); recent.reload(); };
  const warn = workers.data ? workers.data.warn_count : 3;
  return (
    <>
      <PageHead title="Workers and points" />
      <Stale error={workers.error} />
      <p className="subline">
        A compliance mistake is a PPE item taken off during a shift for longer than the limit. The first {warn} each month
        are warnings; every later one is a penalty that a manager confirms or waives. A fully compliant shift earns reward points.
        Offline items and sensor faults are equipment faults and never count against the worker.
      </p>

      <section className="block">
        <h2>Penalties waiting for a decision</h2>
        {pending.data && (pending.data.points.length === 0 ? <Empty>No penalty is waiting.</Empty> : (
          <ul className="pending">
            {pending.data.points.map((p) => (
              <li key={p.id}>
                <div>
                  <strong>{p.worker}</strong> <span className="muted">{p.reason}</span>
                  {p.violation && <div className="muted">Vest {p.violation.vest_id}: {p.violation.nodes.map((n) => ITEM[n]).join(", ")} off at {when(p.violation.start)} for {duration(p.violation.duration_s)}</div>}
                </div>
                {write ? <Decide p={p} done={reload} /> : <span className="muted">Waiting for a manager</span>}
              </li>
            ))}
          </ul>
        ))}
      </section>

      <section className="block">
        <h2>Workers</h2>
        {write && <AddWorker done={workers.reload} />}
        {workers.data && (workers.data.workers.length === 0 ? <Empty>No workers yet. Add the first one above.</Empty> : (
          <table>
            <thead><tr><th>Name</th><th>Employee id</th><th>Site</th><th>Kit now</th><th>Mistakes this month</th><th className="right">Points</th></tr></thead>
            <tbody>
              {workers.data.workers.map((w) => (
                <tr key={w.id} className={w.active ? undefined : "muted"}>
                  <td>{w.name}{!w.active && " (inactive)"}</td>
                  <td>{w.employee_id}</td>
                  <td>{w.site}</td>
                  <td>{w.kit ? "Vest " + w.kit : "–"}</td>
                  <td><Mistakes n={w.mistakes_this_month} of={warn} /></td>
                  <td className={"right points" + (w.score < 0 ? " neg" : w.score > 0 ? " pos" : "")}>{w.score > 0 ? "+" + w.score : w.score}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </section>

      <section className="block">
        <h2>Latest entries</h2>
        {recent.data && (recent.data.points.length === 0 ? <Empty>No warnings, penalties or rewards yet.</Empty> : (
          <table>
            <thead><tr><th>When</th><th>Worker</th><th>Entry</th><th>Status</th><th className="right">Points</th></tr></thead>
            <tbody>
              {recent.data.points.slice(0, 40).map((p) => (
                <tr key={p.id}>
                  <td>{when(p.created)}</td>
                  <td>{p.worker}</td>
                  <td>{p.reason}{p.note ? <span className="muted"> ({p.note})</span> : null}</td>
                  <td className={"pt-" + p.status}>{p.status === "auto" ? (p.kind === "reward" ? "earned" : "recorded") : p.status}</td>
                  <td className="right">{p.points > 0 ? "+" + p.points : p.points}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </section>
    </>
  );
}
