// Overview panels: what is being built now and what waits on the owner.

const PANELS = [
  ["Now building", "now_building", "Nothing building"],
  ["Waiting on you", "waiting_on_you", "Nothing needs you"],
];

export function glancePanels(data) {
  return PANELS.map(([title, key, empty]) => {
    const rows = data[key] ?? [];
    const total = data[`${key}_total`] ?? rows.length;
    const stale = data[`${key}_stale`] ?? [];
    return {
      title: total > rows.length ? `${title} (${rows.length} of ${total})` : title,
      note: stale.length ? `Stale: ${stale.join(", ")} not ready` : rows.length ? "" : empty,
      rows: rows.map((row) => ({
        group: key === "now_building" ? row.division || "No division" : null,
        text: [row.label ?? row.question, key === "waiting_on_you" && row.division, row.repo, row.priority, row.state, row.age].filter(Boolean).join(" · "),
        route: row.route,
        id: row.id,
      })),
    };
  });
}

export function renderPanels(data, results, makeButton, showDetail) {
  for (const panel of glancePanels(data)) {
    const heading = document.createElement("h2");
    heading.textContent = panel.title;
    results.append(heading);
    if (panel.note) {
      const note = document.createElement("p");
      note.textContent = panel.note;
      results.append(note);
    }
    let group = null;
    for (const row of panel.rows) {
      if (row.group !== null && row.group !== group) {
        group = row.group;
        const sub = document.createElement("h3");
        sub.textContent = group;
        results.append(sub);
      }
      const entry = makeButton(row.text, () => showDetail(row.route, row.id));
      entry.dataset.rowId = row.id;
      results.append(entry);
    }
  }
}

export function decisionPage(byId, change) {
  const previous = byId("previous-page");
  const next = byId("next-page");
  const size = 25;
  let offset = 0;
  const move = (value) => {
    offset = value;
    change();
  };
  previous.addEventListener("click", () => move(Math.max(0, offset - size)));
  next.addEventListener("click", () => move(offset + size));
  return {
    get offset() { return offset; },
    filters(section) {
      return { limit: size, offset, state: section === "deferred" ? "deferred" : "pending" };
    },
    reset() {
      offset = 0;
      byId("decision-pages").hidden = true;
    },
    paint(total) {
      if (total !== null && offset >= total && offset > 0) {
        move(Math.max(0, Math.ceil(total / size) * size - size));
        return;
      }
      byId("decision-pages").hidden = offset === 0 && !(total > size);
      previous.disabled = offset === 0;
      next.disabled = offset + size >= (total ?? 0);
    },
  };
}

const subviews = {
  overview: [], work: ["divisions", "workers", "runs", "queue"],
  decisions: ["decisions", "deferred", "holds"], usage: [],
};

export function wireViews(byId, button, change) {
  for (const entry of byId("views").querySelectorAll("button")) {
    entry.addEventListener("click", () => {
      const next = entry.dataset.view;
      change(next, next === "work" ? "divisions" : next);
    });
  }
  return (view, section) => {
    for (const entry of byId("views").querySelectorAll("button")) {
      if (entry.dataset.view === view) entry.setAttribute("aria-current", "page");
      else entry.removeAttribute("aria-current");
    }
    const sections = byId("sections");
    const allowed = subviews[view];
    sections.replaceChildren();
    sections.hidden = !allowed.length;
    for (const item of allowed) {
      const entry = button(item === "decisions" ? "Owner queue" : item, () => change(view, item));
      entry.setAttribute("aria-pressed", String(item === section));
      sections.append(entry);
    }
  };
}
