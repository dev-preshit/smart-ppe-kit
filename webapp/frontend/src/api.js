import { useCallback, useEffect, useRef, useState } from "react";

function csrf() {
  const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

/** JSON call to the Django API. Aborts after 5 s so a stuck request never freezes a page. */
export async function api(path, { method = "GET", body } = {}) {
  const ac = new AbortController();
  const t = setTimeout(() => ac.abort(), 5000);
  try {
    const r = await fetch("/api/" + path, {
      method,
      signal: ac.signal,
      credentials: "same-origin",
      cache: "no-store",
      headers: method === "GET" ? {} : { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new ApiError(r.status, data.error || data.detail || "The server answered " + r.status);
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new ApiError(0, "The server did not answer in 5 s.");
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "The server cannot be reached.");
  } finally {
    clearTimeout(t);
  }
}

/** Load path now and every `everyMs` (0 = once). Returns {data, error, reload}. */
export function usePoll(path, everyMs = 2000) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const alive = useRef(true);
  const reload = useCallback(async () => {
    try {
      const d = await api(path);
      if (alive.current) { setData(d); setError(null); }
    } catch (e) {
      if (alive.current) setError(e.message);
    }
  }, [path]);
  useEffect(() => {
    alive.current = true;
    reload();
    const id = everyMs ? setInterval(reload, everyMs) : null;
    return () => { alive.current = false; if (id) clearInterval(id); };
  }, [reload, everyMs]);
  return { data, error, reload };
}
