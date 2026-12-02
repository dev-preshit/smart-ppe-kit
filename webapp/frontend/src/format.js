const two = (n) => String(n).padStart(2, "0");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "14:03:27" today, "28 Nov 14:03" on other days. Times are shown in this PC's local time. */
export function when(iso) {
  if (!iso) return "never";
  const d = new Date(iso);
  const now = new Date();
  const hms = two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds());
  if (d.toDateString() === now.toDateString()) return hms;
  return d.getDate() + " " + MONTHS[d.getMonth()] + " " + hms.slice(0, 5);
}

/** Full local time with milliseconds (tooltips, history). */
export function exact(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" +
    two(d.getMinutes()) + ":" + two(d.getSeconds()) + "." + String(d.getMilliseconds()).padStart(3, "0");
}

export function ago(iso, nowIso) {
  if (!iso) return "never";
  const s = Math.max(0, Math.round(((nowIso ? new Date(nowIso) : new Date()) - new Date(iso)) / 1000));
  if (s < 60) return s + " s ago";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " d ago";
}

export function duration(s) {
  if (s == null) return "still open";
  s = Math.round(s);
  if (s < 60) return s + " s";
  return Math.floor(s / 60) + " min " + two(s % 60) + " s";
}

export const ITEM = { 1: "Left boot", 2: "Right boot", 3: "Left glove", 4: "Right glove", 5: "Helmet" };

/** Plain words for an alert key such as NOT_WORN:3. */
export function alertText(key) {
  const [kind, node] = key.split(":");
  const item = ITEM[node];
  switch (kind) {
    case "NOT_WORN": return item + " taken off";
    case "OFFLINE": return item + " not heard from";
    case "COUNTER_ANOMALY": return item + " sent an old counter (possible replay)";
    case "HUB_SILENT": return "Hub silent for more than 3 min";
    default: return key;
  }
}

export const STATE_WORDS = { WORN: "Worn", NOT_WORN: "Not worn", OFFLINE: "Offline", UNKNOWN: "No data yet" };
