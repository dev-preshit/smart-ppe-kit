import { useState } from "react";

import { api, usePoll } from "../api.js";
import { when } from "../format.js";
import { Empty, PageHead, Stale } from "../ui.jsx";

export default function AssignPage() {
  const kits = usePoll("kits", 3000);
  const workers = usePoll("workers", 3000);
  const open = usePoll("assignments?open=1", 3000);
  const [vest, setVest] = useState("");
  const [worker, setWorker] = useState("");
  const [msg, setMsg] = useState(null);

  const spare = kits.data ? kits.data.kits.filter((k) => k.status === "spare") : [];
  const free = workers.data ? workers.data.workers.filter((w) => w.active && w.kit == null) : [];
  const reloadAll = () => { kits.reload(); workers.reload(); open.reload(); };

  async function assign(e) {
    e.preventDefault();
    try {
      await api("assign", { method: "POST", body: { vest_id: Number(vest), worker_id: Number(worker) } });
      const w = free.find((x) => String(x.id) === worker);
      setMsg({ ok: true, text: `Vest ${vest} assigned to ${w ? w.name : "the worker"}.` });
      setVest(""); setWorker("");
      reloadAll();
    } catch (ex) { setMsg({ ok: false, text: ex.message }); }
  }

  async function giveBack(a) {
    try {
      await api("return", { method: "POST", body: { vest_id: a.vest_id } });
      setMsg({ ok: true, text: `Vest ${a.vest_id} given back by ${a.worker}. The shift is closed.` });
      reloadAll();
    } catch (ex) { setMsg({ ok: false, text: ex.message }); }
  }

  return (
    <>
      <PageHead title="Assign kits" />
      <Stale error={kits.error || workers.error} />
      <form className="assign-form block" onSubmit={assign}>
        <label>Vest
          <select value={vest} onChange={(e) => setVest(e.target.value)}>
            <option value="">Choose a spare vest</option>
            {spare.map((k) => <option key={k.vest_id} value={k.vest_id}>{(k.label || "Vest " + k.vest_id) + (k.site ? ", " + k.site : "")}</option>)}
          </select>
        </label>
        <label>Worker
          <select value={worker} onChange={(e) => setWorker(e.target.value)}>
            <option value="">Choose a worker without a kit</option>
            {free.map((w) => <option key={w.id} value={w.id}>{w.name} ({w.employee_id})</option>)}
          </select>
        </label>
        <button className="primary" disabled={!vest || !worker}>Assign kit</button>
        <p className="hint">The shift starts now. Compliance mistakes count only while a vest is assigned.</p>
      </form>
      {msg && <p className={msg.ok ? "notice" : "error"} role="status">{msg.text}</p>}
      <section className="block">
        <h2>On shift</h2>
        {open.data && (open.data.assignments.length === 0 ? <Empty>No vest is assigned. Choose a vest and a worker above.</Empty> : (
          <table>
            <thead><tr><th>Vest</th><th>Worker</th><th>Since</th><th>Assigned by</th><th></th></tr></thead>
            <tbody>
              {open.data.assignments.map((a) => (
                <tr key={a.id}>
                  <td>Vest {a.vest_id}</td>
                  <td>{a.worker}</td>
                  <td>{when(a.start)}</td>
                  <td className="muted">{a.by || "–"}</td>
                  <td className="right"><button onClick={() => giveBack(a)}>Give back</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </section>
    </>
  );
}
