import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { detailPath, listPath, rowsFrom, sourceStatus } from "../../dashboard_web/dashboard_api.js";

const envelope = JSON.parse(readFileSync(new URL("client_parity.json", import.meta.url), "utf8"));
assert.deepEqual(rowsFrom(envelope).map((row) => row.id), ["w:p1", "w:p2"]);
assert.equal(envelope.data.total, 2);
assert.equal(sourceStatus(envelope, "workers"), "herdr: ready");
assert.equal(listPath("workers", { q: "[1]", limit: "50" }), "/api/v1/workers?q=%5B1%5D&limit=50");
assert.equal(detailPath("workers", "w:p2"), "/api/v1/workers/w%3Ap2");
