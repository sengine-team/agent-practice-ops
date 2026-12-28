import { actionForm } from "./dashboard_actions.js";
import { get, listPath, sourceStatus } from "./dashboard_api.js";
import { button, fields, findRow, loadDetail, renderList, setStatus } from "./dashboard_render.js";

import { decisionPage, wireViews } from "./dashboard_glance.js";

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
  const pager = decisionPage(byId, refresh);
  const decisionList = () => ["decisions", "deferred"].includes(section);
  const endpoint = () => decisionList() ? "decisions" : section;
  const actions = actionForm(byId, () => ({ token, target }), refresh);
  const paintViews = wireViews(byId, button, change);

  const authRecovery = new Map([
    ["identity", () => setStatus(byId("status"), "Dashboard access denied. Check your Serve identity.")],
    ["credentials", () => {
      byId("connect").hidden = false;
      byId("token").focus();
      setStatus(byId("status"), "Credentials expired or invalid. Enter the current dashboard token.");
    }],
  ]);

  function showDetail(kind, id, row = {}) {
    actions.hide();
    target = { kind: kind === "deferred" ? "decisions" : kind, id };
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
    const signature = JSON.stringify([pager.offset, data]);
    if (signature === fingerprint) return;
    fingerprint = signature;
    if (decisionList()) pager.paint(data.total);
    renderList({ data, section, count: byId("count"), results, showDetail, offset: pager.offset });
  }

  function handlePollError(error, requested) {
    if (requested !== version) return;
    const recover = authRecovery.get(error.message);
    if (!recover) {
      setStatus(byId("status"), mostRecent ? "Offline · Showing the last results" : "Offline · Waiting for the dashboard");
      return;
    }
    token = ""; mostRecent = null; fingerprint = "";
    closeDetail(false);
    results.replaceChildren(); byId("count").textContent = "";
    byId("dashboard").hidden = true;
    recover();
  }
  async function poll() {
    if (!byId("connect").hidden || document.hidden || inFlight) return;
    inFlight = true;
    pending = false;
    const requested = version;
    try {
      const filters = { ...saved.get(section) };
      if (decisionList()) Object.assign(filters, pager.filters(section));
      const envelope = await get(listPath(endpoint(), filters), token);
      if (requested !== version || !envelope) return;
      if (byId("dashboard").hidden) {
        byId("dashboard").hidden = false;
        actions.connect();
      }
      mostRecent = envelope;
      paintList(envelope.data);
      setStatus(byId("status"), sourceStatus(envelope, endpoint()));
      await loadDetail({ target, token, current: () => requested === version, section, envelope,
        content: byId("detail-content"), notice: byId("detail-status"), actions });
    } catch (error) {
      handlePollError(error, requested);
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
    pager.reset();
    mostRecent = null;
    view = nextView;
    fingerprint = "";
    results.replaceChildren();
    byId("count").textContent = "";
    paintViews(view, section);
    form.reset();
    for (const [name, value] of Object.entries(saved.get(section) ?? {})) form.elements.namedItem(name).value = value;
    form.hidden = section === "overview";
    byId("search-filter").hidden = section === "usage";
    byId("division-filter").hidden = section === "holds";
    byId("usage-filters").hidden = section !== "usage";
    byId("jump").hidden = ["overview", "usage"].includes(section);
    setStatus(byId("status"), "Loading…");
    refresh();
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const filters = {};
    for (const input of form.querySelectorAll("input, select")) {
      if (!input.closest("[hidden]")) filters[input.name] = input.value;
    }
    pager.reset();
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
    change(view, section);
  });
  byId("jump").addEventListener("submit", (event) => {
    event.preventDefault();
    showDetail(section, byId("target-id").value.trim());
  });
  byId("back").addEventListener("click", () => closeDetail());
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void poll(); });
  setInterval(() => { void poll(); }, 2000);
  refresh();
}

if (typeof document !== "undefined") start();
