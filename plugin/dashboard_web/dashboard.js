import { actionForm } from "./dashboard_actions.js";
import { detailPath, get, listPath, sourceStatus } from "./dashboard_api.js";
import { button, fields, findRow, renderDetail, renderList } from "./dashboard_render.js";

const subviews = {
  overview: [], work: ["divisions", "workers", "runs", "queue"],
  decisions: ["decisions", "holds"], usage: [],
};

function start() {
  const byId = (id) => document.getElementById(id);
  const form = byId("filters");
  const results = byId("results");
  const saved = new Map();
  let token = "";
  let view = "overview";
  let section = "overview";
  let target = null;
  let version = 0;
  let inFlight = false;
  let pending = false;
  let fingerprint = "";
  let returnFocus = null;
  let scrollBeforeDetail = 0;
  let mostRecent = null;
  const actions = actionForm(byId, () => ({ token, target }), refresh);

  function status(message) {
    const node = byId("status");
    if (node.textContent !== message) node.textContent = message;
  }

  function showDetail(kind, id, row = {}) {
    target = { kind, id };
    returnFocus = document.activeElement;
    scrollBeforeDetail = window.scrollY;
    byId("detail").hidden = false;
    byId("panels").classList.add("show-detail");
    byId("detail-status").textContent = "Loading details…";
    byId("detail-content").replaceChildren(fields(row));
    byId("back").focus();
    refresh();
  }

  function closeDetail(restore = true) {
    target = null;
    byId("detail").hidden = true;
    actions.hide();
    byId("panels").classList.remove("show-detail");
    byId("detail-content").replaceChildren();
    if (restore) {
      const next = returnFocus?.isConnected ? returnFocus
        : findRow(results, returnFocus?.dataset.rowId);
      (next ?? byId("views").querySelector('[aria-current="page"]')).focus();
      window.scrollTo(0, scrollBeforeDetail);
      refresh();
    }
  }

  function paintList(data) {
    const signature = JSON.stringify(data);
    if (signature === fingerprint) return;
    fingerprint = signature;
    renderList({ data, section, count: byId("count"), results, showDetail });
  }

  async function poll() {
    if (!token || document.hidden || inFlight) return;
    inFlight = true;
    pending = false;
    const requested = version;
    try {
      const envelope = await get(listPath(section, saved.get(section)), token);
      if (requested !== version || !envelope) return;
      mostRecent = envelope;
      paintList(envelope.data);
      status(sourceStatus(envelope, section));
      if (target) {
        const detail = await get(detailPath(target.kind, target.id), token);
        if (requested !== version) return;
        renderDetail({ detail, target, section, envelope,
          content: byId("detail-content"), notice: byId("detail-status") });
        actions.render(detail?.data.allowed_actions?.length);
      }
    } catch (error) {
      if (requested !== version) return;
      if (error.message === "credentials") {
        token = "";
        mostRecent = null;
        fingerprint = "";
        closeDetail(false);
        results.replaceChildren();
        byId("count").textContent = "";
        byId("dashboard").hidden = true;
        byId("connect").hidden = false;
        byId("token").focus();
        status("Credentials expired or invalid. Enter the current dashboard token.");
      } else {
        status(mostRecent ? "Offline · Showing the last results" : "Offline · Waiting for the dashboard");
      }
    } finally {
      inFlight = false;
      if (pending) void poll();
    }
  }

  function refresh() {
    version += 1;
    pending = true;
    void poll();
  }

  function change(nextView, nextSection) {
    closeDetail(false);
    section = nextSection;
    mostRecent = null;
    view = nextView;
    fingerprint = "";
    results.replaceChildren();
    byId("count").textContent = "";
    for (const entry of byId("views").querySelectorAll("button")) {
      if (entry.dataset.view === view) entry.setAttribute("aria-current", "page");
      else entry.removeAttribute("aria-current");
    }
    const sections = byId("sections");
    const allowed = subviews[view];
    sections.replaceChildren();
    sections.hidden = !allowed.length;
    for (const item of allowed) {
      const entry = button(item, () => change(view, item));
      entry.setAttribute("aria-pressed", String(item === section));
      sections.append(entry);
    }
    form.reset();
    for (const [name, value] of Object.entries(saved.get(section) ?? {})) form.elements.namedItem(name).value = value;
    form.hidden = section === "overview";
    byId("search-filter").hidden = section === "usage";
    byId("division-filter").hidden = section === "holds";
    byId("usage-filters").hidden = section !== "usage";
    byId("jump").hidden = ["overview", "usage"].includes(section);
    status(token ? "Loading…" : "Enter the dashboard token to connect.");
    refresh();
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const filters = {};
    for (const input of form.querySelectorAll("input, select")) {
      if (!input.closest("[hidden]")) filters[input.name] = input.value;
    }
    saved.set(section, filters);
    closeDetail(false);
    refresh();
  });

  byId("connect").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = byId("token");
    token = input.value.trim();
    input.value = "";
    if (!token) return;
    byId("connect").hidden = true;
    byId("dashboard").hidden = false;
    change(view, section);
    actions.connect();
  });
  byId("jump").addEventListener("submit", (event) => {
    event.preventDefault();
    showDetail(section, byId("target-id").value.trim());
  });
  byId("back").addEventListener("click", () => closeDetail());
  for (const entry of byId("views").querySelectorAll("button")) {
    entry.addEventListener("click", () => {
      const next = entry.dataset.view;
      change(next, next === "work" ? "divisions" : next);
    });
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void poll(); });
  setInterval(() => { void poll(); }, 2000);
}

if (typeof document !== "undefined") start();
