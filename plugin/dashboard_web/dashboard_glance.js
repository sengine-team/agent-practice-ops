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
        text: [row.label ?? row.question, row.repo, row.state, row.age].filter(Boolean).join(" · "),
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
