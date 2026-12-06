"""MOCK agent backend for bench/runner.py (P2-1): no process, no API, no cost.

It stands in for the host CLI. For each attempt it writes what the real
host would leave behind (a Claude Code transcript or Codex JSONL) with a
usage that prices to exactly `cell_usd` under MOCK_PRICE_TABLE, so the
runner's P1-4 ledger, pricing and budget code paths all run for real.

  cell_usd      cost per cell (input tokens = cell_usd * 1e6 at $1/M)
  log_sd        optional log-normal noise per cell (seeded by cell id)
  arm_ratio     optional {arm: true cost ratio} for analysis smoke tests
  solve_rate    share of cells that solve, decided by a hash of the cell
  infra_fail    {cell_id: n}: the first n attempts fail before any API call
  inactive      arm ids that leave no activation evidence (P2-4 probe tests);
                every other arm with probes gets the evidence they look for
                (bench/arms/activation.simulate)
"""
from __future__ import annotations

import hashlib
import math
import os
import random

MOCK_MODEL = "tokenme-mock-1"
MOCK_PRICE_TABLE = [{
    "model": MOCK_MODEL, "effective_date": "2000-01-01", "source_url": "bench/hosts/mock.py",
    "input": 1.0, "cached_input": 0.1, "cache_write_5m": 1.25, "cache_write_1h": 2.0,
    "output": 5.0, "verification": "mock price row for bench tests; not a real price",
}]


def _unit(*parts):
    h = hashlib.sha256(":".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:8], "big") / float(1 << 64)


class MockAgent:
    name = "mock"

    def __init__(self, cell_usd=0.05, log_sd=0.0, arm_ratio=None, solve_rate=0.8,
                 infra_fail=None, tool_calls=2, seed=0, inactive=()):
        self.inactive = set(inactive or ())
        self.cell_usd = float(cell_usd)
        self.log_sd = float(log_sd)
        self.arm_ratio = dict(arm_ratio or {})
        self.solve_rate = float(solve_rate)
        self.infra_fail = dict(infra_fail or {})
        self.tool_calls = int(tool_calls)
        self.seed = seed

    def max_cell_usd(self):
        """Upper estimate of one cell's cost (the runner's budget prior)."""
        ratio = max([1.0] + [float(r) for r in self.arm_ratio.values()])
        return self.cell_usd * ratio * math.exp(3.0 * self.log_sd)

    def run(self, host, cell, attempt, prompt, workspace, cell_dir, env, argv):
        """Outcome dict like RealAgent.run(): returncode, stdout, stderr, infra_error, ..."""
        if attempt <= self.infra_fail.get(cell["cell_id"], 0):
            return {"returncode": None, "stdout": b"", "stderr": b"mock: simulated "
                    b"infrastructure failure before the first API call\n",
                    "infra_error": "mock_pre_api_failure", "timed_out": False,
                    "duration_s": 0.0}
        rng = random.Random("%s:%s" % (self.seed, cell["cell_id"]))
        usd = self.cell_usd * self.arm_ratio.get(cell["arm"], 1.0)
        if self.log_sd:
            usd *= math.exp(rng.gauss(0.0, self.log_sd))
        tokens = max(1, int(round(usd * 1e6)))
        stdout = host.mock_output(cell_dir, "mock-%s-a%d" % (cell["cell_id"], attempt),
                                  MOCK_MODEL, tokens, 0, self.tool_calls)
        spec = cell.get("arm_spec") or {}
        if (spec.get("activation") or {}).get("probes") and cell["arm"] not in self.inactive:
            # write what the arm's activation probes look for (P2-4); a dry
            # run of the probe code, never evidence about a host
            import activation
            stdout += activation.simulate(spec, host.NAME, os.fspath(cell_dir),
                                          os.fspath(workspace))
        solved = _unit(self.seed, cell["task"], cell["arm"], cell["repeat"]) < self.solve_rate
        with open(os.path.join(os.fspath(workspace), "FINAL_RESPONSE.md"), "w",
                  encoding="utf-8") as f:
            f.write("mock final response\n")
        return {"returncode": 0, "stdout": stdout, "stderr": b"", "infra_error": None,
                "timed_out": False, "duration_s": 0.0,
                "quality": {"solved": solved, "source": "mock"},
                "activated": cell.get("injection_kind", "none") != "none" or None}
