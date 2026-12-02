import "@fontsource/barlow/400.css";
import "@fontsource/barlow/500.css";
import "@fontsource/barlow/600.css";
import "@fontsource/barlow-condensed/500.css";
import "@fontsource/barlow-condensed/600.css";
import "./styles.css";

import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, NavLink, Route, Routes, useNavigate } from "react-router-dom";

import { api } from "./api.js";
import { Auth, useAuth } from "./auth.js";
import AdminPage from "./pages/Admin.jsx";
import AlertsPage from "./pages/Alerts.jsx";
import AssignPage from "./pages/Assign.jsx";
import LoginPage from "./pages/Login.jsx";
import NodesPage from "./pages/Nodes.jsx";
import OverviewPage from "./pages/Overview.jsx";
import ReportsPage from "./pages/Reports.jsx";
import VestPage from "./pages/Vest.jsx";
import WorkersPage from "./pages/Workers.jsx";
import { PpeSign } from "./signs.jsx";

const NAV = [
  { to: "/", label: "Site now", roles: ["admin", "manager", "authority"] },
  { to: "/nodes", label: "All PPE items", roles: ["admin", "manager", "authority"] },
  { to: "/alerts", label: "Alerts", roles: ["admin", "manager"] },
  { to: "/assign", label: "Assign kits", roles: ["admin", "manager"] },
  { to: "/workers", label: "Workers and points", roles: ["admin", "manager", "authority"] },
  { to: "/reports", label: "Reports", roles: ["admin", "manager", "authority"] },
  { to: "/admin", label: "Admin", roles: ["admin"] },
];

const ROLE_WORDS = { admin: "Administrator", manager: "Site manager", authority: "Inspector (read only)" };

function Shell({ children }) {
  const { me, setMe } = useAuth();
  const nav = useNavigate();
  async function logout() {
    await api("logout", { method: "POST" }).catch(() => {});
    setMe({ user: null });
    nav("/login");
  }
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">
          <PpeSign node={5} state="WORN" size={34} />
          <div>
            <div className="brand-name">Smart PPE</div>
            <div className="brand-sub">Compliance board</div>
          </div>
        </div>
        <nav>
          {NAV.filter((n) => n.roles.includes(me.role)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}>{n.label}</NavLink>
          ))}
        </nav>
        <div className="who">
          <div className="who-name">{me.user}</div>
          <div className="who-role">{ROLE_WORDS[me.role]}</div>
          <button className="link" onClick={logout}>Log out</button>
        </div>
        <p className="demo-note">Demo web app. The tested dashboard (TC-60..63) is dashboard/.</p>
      </aside>
      <main className="main">{children}</main>
    </div>
  );
}

function Guard({ roles, children }) {
  const { me } = useAuth();
  if (!me.user) return <Navigate to="/login" replace />;
  if (roles && !roles.includes(me.role)) return <Navigate to="/" replace />;
  return <Shell>{children}</Shell>;
}

function App() {
  const [me, setMe] = useState(null);
  useEffect(() => {
    api("me").then(setMe).catch(() => setMe({ user: null }));
  }, []);
  if (me === null) return <div className="boot">Loading…</div>;
  const A = ["admin"], AM = ["admin", "manager"];
  return (
    <Auth.Provider value={{ me, setMe }}>
      <Routes>
        <Route path="/login" element={me.user ? <Navigate to="/" replace /> : <LoginPage />} />
        <Route path="/" element={<Guard><OverviewPage /></Guard>} />
        <Route path="/vest/:vestId" element={<Guard><VestPage /></Guard>} />
        <Route path="/nodes" element={<Guard><NodesPage /></Guard>} />
        <Route path="/alerts" element={<Guard roles={AM}><AlertsPage /></Guard>} />
        <Route path="/assign" element={<Guard roles={AM}><AssignPage /></Guard>} />
        <Route path="/workers" element={<Guard><WorkersPage /></Guard>} />
        <Route path="/reports" element={<Guard><ReportsPage /></Guard>} />
        <Route path="/admin" element={<Guard roles={A}><AdminPage /></Guard>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Auth.Provider>
  );
}

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <BrowserRouter><App /></BrowserRouter>
  </StrictMode>
);
