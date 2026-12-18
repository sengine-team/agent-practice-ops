import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { detailPath, listPath, rowsFrom, sourceStatus } from "../../dashboard_web/dashboard_api.js";
import { glancePanels } from "../../dashboard_web/dashboard_glance.js";

const envelope = JSON.parse(readFileSync(new URL("client_parity.json", import.meta.url), "utf8"));
assert.deepEqual(rowsFrom(envelope).map((row) => row.id), ["w:p1", "w:p2"]);
assert.equal(envelope.data.total, 2);
assert.equal(sourceStatus(envelope, "workers"), "herdr: ready");
assert.equal(listPath("workers", { q: "[1]", limit: "50" }), "/api/v1/workers?q=%5B1%5D&limit=50");
assert.equal(detailPath("workers", "w:p2"), "/api/v1/workers/w%3Ap2");

const glance = JSON.parse(readFileSync(new URL("overview_glance.json", import.meta.url), "utf8"));
const [building, waiting] = glancePanels(glance);
assert.equal(building.title, "Now building (2 of 14)");
assert.equal(building.note, "");
assert.deepEqual(building.rows.map((row) => [row.group, row.route, row.id]),
  [["practice", "runs", "r-1"], ["practice", "dispatches", "d-1"]]);
assert.equal(building.rows[1].text, "Add dashboard panels. · agent-practice-ops · working · 10m");
assert.equal(waiting.note, "Stale: holds not ready");
const [, empty] = glancePanels({ ...glance, waiting_on_you_stale: [] });
assert.equal(empty.note, "Nothing needs you");
assert.equal(glancePanels({})[0].note, "Nothing building");
