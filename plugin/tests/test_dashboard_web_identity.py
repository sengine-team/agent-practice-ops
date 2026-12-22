"""The browser requests a token only when the dashboard challenges with Bearer."""

import subprocess
from pathlib import Path


def test_prompts_only_after_bearer_challenge() -> None:
    root = Path(__file__).resolve().parents[1] / "dashboard_web"
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
import assert from "node:assert/strict";
import {get,action} from "./dashboard_api.js";
for (const challenge of ["Bearer",""]) {
  globalThis.fetch=async (path,options)=>{
    assert.equal(options.headers.Authorization,undefined);
    assert.equal(options.headers["X-Agent-Ops-Dashboard"],"1");
    return new Response("{}",{status:401,headers:{"WWW-Authenticate":challenge}});
  };
  await assert.rejects(get("/api/v1/overview",""), challenge ? /credentials/ : /identity/);
  await assert.rejects(action("","id",{}), /unavailable/);
}
""",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=4,
    )
    assert result.returncode == 0, result.stderr
