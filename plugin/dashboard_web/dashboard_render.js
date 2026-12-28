import { detailPath, get, rowsFrom } from "./dashboard_api.js";
import { renderPanels } from "./dashboard_glance.js";

function display(value) {
  return value === null || value === undefined ? "Unknown" : String(value);
}

function label(key) {
  return key.replaceAll("_", " ");
}

export function setStatus(node, message) {
  if (node.textContent !== message) node.textContent = message;
}

export function fields(values) {
  const list = document.createElement("dl");
  for (const [key, value] of Object.entries(values)) {
    const term = document.createElement("dt");
    term.textContent = label(key);
    const definition = document.createElement("dd");
    if (key === "key" && Array.isArray(value)) {
      definition.textContent = value.map(display).join(" · ");
    } else if (Array.isArray(value)) {
      for (const row of value) definition.append(fields(row));
    } else if (value && typeof value === "object") {
      definition.append(fields(value));
    } else if (key === "estimated_usd_micros" && Number.isInteger(value)) {
      definition.textContent = `USD ${(value / 1_000_000).toFixed(6)}`;
    } else {
      definition.textContent = display(value);
    }
    list.append(term, definition);
  }
  return list;
}

export function button(text, action) {
  const item = document.createElement("button");
  item.type = "button";
  item.textContent = text;
  item.addEventListener("click", action);
  return item;
}

export function findRow(results, id) {
  return [...results.querySelectorAll("button")].find((entry) => entry.dataset.rowId === id);
}

export function renderList({ data, section, count, results, showDetail, offset = 0 }) {
  const focusedId = document.activeElement?.dataset.rowId;
  results.replaceChildren();
  const rows = rowsFrom({ data });
  count.textContent = section === "overview" ? "" : data.total === null
    ? "Results unavailable" : `Showing ${rows.length ? offset + 1 : 0}–${offset + rows.length} of ${data.total}`;
  if (section === "overview") {
    renderPanels(data, results, button, showDetail);
    results.append(fields({ counts: data.counts, usage_24h: data.usage_24h }));
  }
  if (section === "usage") {
    const { items, total, ...summary } = data;
    results.append(fields(summary));
  }
  if (data.tier_counts) results.append(fields(data.tier_counts));
  renderRows(rows, section, results, showDetail);
  if (section !== "overview" && data.total === 0) {
    const empty = document.createElement("p");
    empty.textContent = "No results.";
    results.append(empty);
  }
  findRow(results, focusedId)?.focus({ preventScroll: true });
}

function renderRows(rows, section, results, showDetail) {
  let tier = null;
  for (const row of rows) {
    if (row.tier && row.tier !== tier) {
      tier = row.tier;
      const heading = document.createElement("h2");
      heading.textContent = tier.replaceAll("-", " ");
      results.append(heading);
    }
    if (section === "usage") {
      results.append(fields(row));
    } else {
      const name = row.label || row.question || row.target_id || row.id;
      const text = ["decisions", "deferred"].includes(section)
        ? [name, row.division, row.priority, row.age].filter(Boolean).join(" · ") : name;
      const entry = button(text, () => showDetail(section, row.id, row));
      entry.dataset.rowId = row.id;
      results.append(entry);
    }
  }
}

export async function loadDetail({ target, token, current, section, envelope, content, notice, actions }) {
  if (!target) return;
  const detail = await get(detailPath(target.kind, target.id), token);
  if (!current()) return;
  renderDetail({ detail, target, section, envelope, content, notice });
  actions.render(detail?.data);
}

export function renderDetail({ detail, target, section, envelope, content, notice }) {
  if (detail) content.replaceChildren(fields(detail.data.item));
  const visible = target.kind !== section || rowsFrom(envelope).some((row) => row.id === target.id);
  notice.textContent = detail && visible ? "" : "This item is outside the current results.";
}
