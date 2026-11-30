import { useEffect, useState } from "react";

import { api, usePoll } from "../api.js";
import { useAuth } from "../auth.js";
import { ago, when } from "../format.js";
import { PageHead, Stale } from "../ui.jsx";

function TokenNote({ t, close }) {
  return (
    <div className="token-note" role="status">
      <p><strong>Hub token for vest {t.kit.vest_id}</strong> (shown only now; copy it into the hub provisioning):</p>
      <code>{t.token}</code>
      <p className="muted">{t.provision}</p>
      <button onClick={close}>I have copied it</button>
    </div>
  );
}

function Kits() {
  const { data, error, reload } = usePoll("kits", 5000);
  const [f, setF] = useState({ vest_id: "", label: "", site: "" });
  const [token, setToken] = useState(null);
  const [err, setErr] = useState("");
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  async function add(e) {
    e.preventDefault();
    try {
      setToken(await api("kits", { method: "POST", body: { ...f, vest_id: Number(f.vest_id) } }));
      setF({ vest_id: "", label: "", site: "" });
      setErr("");
      reload();
    } catch (ex) { setErr(ex.message); }
  }
  async function edit(k, body) {
    try { await api(`kits/${k.vest_id}/edit`, { method: "PATCH", body }); reload(); setErr(""); } catch (ex) { setErr(ex.message); }
  }
  async function newToken(k) {
    if (!window.confirm(`Make a new token for vest ${k.vest_id}? The hub stops being accepted until it is provisioned with the new one.`)) return;
    try { setToken(await api(`kits/${k.vest_id}/token`, { method: "POST" })); } catch (ex) { setErr(ex.message); }
  }
  return (
    <section className="block">
      <h2>Vests (kits)</h2>
      <Stale error={error} />
      <form className="inline-form" onSubmit={add}>
        <input placeholder="Vest id 1–254" value={f.vest_id} onChange={set("vest_id")} inputMode="numeric" aria-label="Vest id" />
        <input placeholder="Name, for example Vest 4" value={f.label} onChange={set("label")} aria-label="Name" />
        <input placeholder="Site" value={f.site} onChange={set("site")} aria-label="Site" />
        <button disabled={!f.vest_id}>Register vest</button>
      </form>
      {err && <p className="error">{err}</p>}
      {token && <TokenNote t={token} close={() => setToken(null)} />}
      {data && (
        <table>
          <thead><tr><th>Vest</th><th>Name</th><th>Site</th><th>Status</th><th>Token ends</th><th>Last message</th><th></th></tr></thead>
          <tbody>
            {data.kits.map((k) => (
              <tr key={k.vest_id}>
                <td>{k.vest_id}</td><td>{k.label}</td><td>{k.site}</td>
                <td>{k.status === "in_use" ? <>in use{k.worker ? " by " + k.worker : ""}</> : (
                  <select value={k.status} onChange={(e) => edit(k, { status: e.target.value })} aria-label={"Status of vest " + k.vest_id}>
                    <option value="spare">spare</option><option value="maintenance">maintenance</option><option value="retired">retired</option>
                  </select>
                )}</td>
                <td><code>…{k.token_hint}</code></td>
                <td>{ago(k.last_message)}</td>
                <td className="right"><button onClick={() => newToken(k)}>New token</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function Users() {
  const { me } = useAuth();
  const { data, reload } = usePoll("users", 0);
  const [f, setF] = useState({ username: "", password: "", role: "manager" });
  const [err, setErr] = useState("");
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  async function add(e) {
    e.preventDefault();
    try { await api("users", { method: "POST", body: f }); setF({ username: "", password: "", role: "manager" }); setErr(""); reload(); }
    catch (ex) { setErr(ex.message); }
  }
  async function toggle(u) {
    try { await api(`users/${u.id}/edit`, { method: "PATCH", body: { active: !u.active } }); reload(); } catch (ex) { setErr(ex.message); }
  }
  return (
    <section className="block">
      <h2>People who log in</h2>
      <form className="inline-form" onSubmit={add}>
        <input placeholder="User name" value={f.username} onChange={set("username")} aria-label="User name" />
        <input type="password" placeholder="Password, 8+ characters" value={f.password} onChange={set("password")} aria-label="Password" autoComplete="new-password" />
        <select value={f.role} onChange={set("role")} aria-label="Role">
          <option value="manager">Site manager</option><option value="authority">Inspector (read only)</option><option value="admin">Administrator</option>
        </select>
        <button disabled={!f.username || !f.password}>Add user</button>
      </form>
      {err && <p className="error">{err}</p>}
      {data && (
        <table>
          <thead><tr><th>User</th><th>Role</th><th>Last login</th><th></th></tr></thead>
          <tbody>
            {data.users.map((u) => (
              <tr key={u.id} className={u.active ? undefined : "muted"}>
                <td>{u.username}</td><td>{u.active ? u.role || "no role" : "switched off"}</td><td>{u.last_login ? when(u.last_login) : "never"}</td>
                <td className="right">{u.username !== me.user && <button onClick={() => toggle(u)}>{u.active ? "Switch off" : "Switch on"}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

const RULES = [
  ["warn_count", "Warnings per month before penalties"],
  ["penalty_points", "Points taken per penalty"],
  ["reward_points", "Points for a fully compliant shift"],
  ["violation_threshold_s", "An item off longer than this counts as a mistake (seconds)"],
  ["reward_min_minutes", "Shortest shift that can earn a reward (minutes)"],
];

function Rules() {
  const [f, setF] = useState(null);
  const [msg, setMsg] = useState(null);
  useEffect(() => { api("settings").then(setF).catch((e) => setMsg({ ok: false, text: e.message })); }, []);
  async function save(e) {
    e.preventDefault();
    try {
      setF(await api("settings", { method: "PUT", body: Object.fromEntries(RULES.map(([k]) => [k, Number(f[k])])) }));
      setMsg({ ok: true, text: "Rules saved. They apply to new mistakes and shifts." });
    } catch (ex) { setMsg({ ok: false, text: ex.message }); }
  }
  if (!f) return null;
  return (
    <section className="block">
      <h2>Points rules</h2>
      <form className="rules" onSubmit={save}>
        {RULES.map(([k, label]) => (
          <label key={k}>{label}<input inputMode="numeric" value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></label>
        ))}
        <button className="primary">Save rules</button>
      </form>
      {msg && <p className={msg.ok ? "notice" : "error"}>{msg.text}</p>}
      <p className="muted">The hub-silence alert is fixed by the requirements at {f.hub_silent_s} s.</p>
    </section>
  );
}

function Audit() {
  const { data } = usePoll("audit", 10000);
  return (
    <section className="block">
      <h2>Audit log</h2>
      {data && (
        <div className="scroll short">
          <table>
            <thead><tr><th>When</th><th>User</th><th>Action</th><th>Detail</th></tr></thead>
            <tbody>{data.audit.map((a, i) => <tr key={i}><td>{when(a.time)}</td><td>{a.user || "–"}</td><td>{a.action.replaceAll("_", " ")}</td><td className="muted">{a.detail}</td></tr>)}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function AdminPage() {
  return (
    <>
      <PageHead title="Admin" />
      <Kits />
      <Users />
      <Rules />
      <Audit />
    </>
  );
}
