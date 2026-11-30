export function PageHead({ title, children }) {
  return (
    <header className="page-head">
      <h1>{title}</h1>
      {children && <div className="page-tools">{children}</div>}
    </header>
  );
}

/** Shown when a poll fails: the page keeps its last data. */
export function Stale({ error }) {
  if (!error) return null;
  return <p className="stale" role="status">{error} Showing the last data received; retrying.</p>;
}

export function Empty({ children }) {
  return <p className="empty">{children}</p>;
}

export function Battery({ value, low }) {
  if (value == null) return <span className="muted">–</span>;
  if (value === 255) return <span className="muted">n/a</span>;
  return (
    <span className={"batt" + (low ? " batt-low" : "")} title={low ? "Low battery (node flag)" : undefined}>
      <span className="batt-bar"><span style={{ width: Math.min(100, value) + "%" }} /></span>
      {value} %
    </span>
  );
}

export function ComplianceBadge({ value }) {
  const words = { COMPLIANT: "Compliant", NON_COMPLIANT: "Not compliant", UNKNOWN: "No data yet" };
  return <span className={"badge badge-" + value.toLowerCase()}>{words[value] || value}</span>;
}
