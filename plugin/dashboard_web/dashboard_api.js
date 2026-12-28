const sources = { divisions: "herdr", workers: "herdr", runs: "runs", dispatches: "dispatches", queue: "queue",
  decisions: "decisions", holds: "holds", usage: "usage" };

export function listPath(section, filters = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "") query.set(key, value);
  }
  return `/api/v1/${section}${query.size ? `?${query}` : ""}`;
}

export function detailPath(section, id) {
  return `/api/v1/${section}/${encodeURIComponent(id)}`;
}

export function rowsFrom(envelope) {
  return Array.isArray(envelope.data.items) ? envelope.data.items : [];
}

export function sourceStatus(envelope, section) {
  const entries = Object.entries(envelope.sources);
  const visible = section === "overview" ? entries : entries.filter(([name]) => name === sources[section]);
  return visible.map(([name, value]) =>
    `${name}: ${value.state}${value.reason ? ` (${value.reason})` : ""}`).join(" · ");
}

function headers(token) {
  const fields = { "X-Agent-Ops-Dashboard": "1" };
  if (token) fields.Authorization = `Bearer ${token}`;
  return fields;
}

export async function get(path, token) {
  const response = await fetch(path, {
    headers: headers(token),
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
  });
  if (response.status === 401 && response.headers.get("WWW-Authenticate") === "Bearer") {
    throw new Error("credentials");
  }
  if (response.status === 401 || response.status === 403) throw new Error("identity");
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("offline");
  const payload = await response.json();
  if (payload.api_version !== 1 || !payload.data || !payload.sources) throw new Error("response");
  return payload;
}

export async function action(token, id, payload) {
  const response = await fetch(`/api/v1/actions${payload ? "" : `/${encodeURIComponent(id)}`}`, {
    method: payload ? "POST" : "GET", body: payload ? JSON.stringify(payload) : undefined,
    headers: { ...headers(token), "Content-Type": "application/json" },
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
  });
  const result = await response.json();
  if (response.ok) return result;
  if (response.status === 404 && !payload) return null;
  const error = new Error(result.error?.message || "Dashboard action unavailable");
  error.retryable = result.error?.retryable ?? true;
  throw error;
}

export function receiptText(result) {
  const receipt = result.receipt ?? result;
  const labels = { recorded: "Recorded", routed: "Routed", acknowledged: "Acknowledged",
    held: "Held", released: "Released", closed: "Closed", deferred: "Deferred" };
  return [labels[receipt.state], labels[result.routing_status], receipt.target_id, receipt.request_id]
    .filter(Boolean).join(" · ");
}

export async function recoverReceipt(token, id, node) {
  if (!id) return;
  try {
    const result = await action(token, id);
    node.textContent = result ? receiptText(result) : `No receipt found for request ${id}`;
  } catch (error) {
    node.textContent = `${error.message} · Request ${id}`;
  }
}
