import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api.js";
import { useAuth } from "../auth.js";
import { VestSigns } from "../signs.jsx";

const ALL_WORN = [1, 2, 3, 4, 5].map((n) => ({ node_id: n, state: "WORN" }));

export default function LoginPage() {
  const { setMe } = useAuth();
  const nav = useNavigate();
  const [username, setU] = useState("");
  const [password, setP] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api("me");                                  // sets the CSRF cookie
      setMe(await api("login", { method: "POST", body: { username, password } }));
      nav("/");
    } catch (ex) {
      setError(ex.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <section className="login-panel">
        <VestSigns nodes={ALL_WORN} size={64} />
        <h1>Every item on, every shift.</h1>
        <p>Live PPE compliance for each vest on site: helmet, gloves and safety boots, reported by the vest's own hub.</p>
      </section>
      <form className="login-form" onSubmit={submit}>
        <h2>Log in</h2>
        <label>User name<input autoFocus value={username} onChange={(e) => setU(e.target.value)} autoComplete="username" /></label>
        <label>Password<input type="password" value={password} onChange={(e) => setP(e.target.value)} autoComplete="current-password" /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy || !username || !password}>{busy ? "Logging in…" : "Log in"}</button>
        <p className="hint">Administrators, site managers and inspectors have their own accounts. Workers do not log in.</p>
      </form>
    </div>
  );
}
