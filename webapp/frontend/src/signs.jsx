// PPE items drawn in the style of ISO 7010 mandatory-action signs (blue disc, white pictogram).
// Worn = the sign itself. Not worn = red ring with a slash. Offline = grey, dashed. No data = pale.
import { ITEM, STATE_WORDS } from "./format.js";

function Boot() {
  return (
    <g fill="currentColor">
      <path d="M22 11h13v21.5l10.6 4.1c3.2 1.2 5.4 3.6 5.4 6.9V45H22z" />
      <rect x="19.5" y="47.5" width="33" height="5.5" rx="1.5" />
    </g>
  );
}

function Glove() {
  return (
    <g fill="currentColor">
      <rect x="23" y="14" width="4.6" height="17" rx="2.3" />
      <rect x="28.6" y="11.5" width="4.6" height="19" rx="2.3" />
      <rect x="34.2" y="12.5" width="4.6" height="18" rx="2.3" />
      <rect x="39.8" y="16" width="4.4" height="15" rx="2.2" />
      <path d="M22.5 27h22v11c0 6-4.5 10-11 10s-11-4-11-10z" />
      <rect x="14.5" y="27.5" width="4.4" height="13" rx="2.2" transform="rotate(-38 16.7 34)" />
      <rect x="25" y="47" width="17" height="5" rx="1.5" />
    </g>
  );
}

function Helmet() {
  return (
    <g fill="currentColor">
      <path d="M15 40a17 17 0 0 1 34 0z" />
      <rect x="30" y="19" width="4" height="12" rx="1.5" fill="var(--sign-ground)" />
      <rect x="11" y="40" width="42" height="5.5" rx="2.5" />
    </g>
  );
}

const PICT = { 1: Boot, 2: Boot, 3: Glove, 4: Glove, 5: Helmet };
const MIRROR = { 1: true, 3: true };          // left items are mirrored

export function PpeSign({ node, state = "UNKNOWN", size = 56 }) {
  const P = PICT[node];
  const cls = "sign sign-" + state.toLowerCase();
  return (
    <svg className={cls} width={size} height={size} viewBox="0 0 64 64" role="img"
         aria-label={ITEM[node] + ": " + (STATE_WORDS[state] || state)}>
      <circle className="sign-disc" cx="32" cy="32" r="29" />
      <g className="sign-pict" transform={MIRROR[node] ? "translate(64 0) scale(-1 1)" : undefined}>
        <P />
      </g>
      {state === "NOT_WORN" && <line className="sign-slash" x1="12" y1="12" x2="52" y2="52" />}
    </svg>
  );
}

/** The five signs of one vest in body order: helmet, gloves, boots. */
export function VestSigns({ nodes, size = 56, labels = false }) {
  const order = [5, 3, 4, 1, 2];
  const byId = Object.fromEntries((nodes || []).map((n) => [n.node_id, n]));
  return (
    <div className={"vest-signs" + (labels ? " with-labels" : "")}>
      {order.map((id) => {
        const n = byId[id] || { node_id: id, state: "UNKNOWN" };
        return (
          <figure key={id} className="vest-sign">
            <PpeSign node={id} state={n.state} size={size} />
            {labels && (
              <figcaption>
                <span className="item">{ITEM[id]}</span>
                <span className={"state st-" + n.state.toLowerCase()}>{STATE_WORDS[n.state] || n.state}</span>
              </figcaption>
            )}
          </figure>
        );
      })}
    </div>
  );
}
