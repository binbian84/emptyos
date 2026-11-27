r"""Mutation table for tests/test_unit_topology_improvements.py — integrity's shared audit.

    python .claude/skills/eos-mutation-verify/run_mutations.py tests/mutations/topology_integrity_shared.py
"""

TARGET = "emptyos/web/topology.py"
TESTS = "tests/test_unit_topology_improvements.py"

MUTATIONS = [
    ("route never asks integrity's shared run",
     "        if shared is not None:\n            try:\n                audit = await shared()",
     "        if False:\n            try:\n                audit = await shared()",
     "test_improvements_route_takes_the_audit_from_integritys_shared_run"),
    ("route drops the shared audit",
     "        return await asyncio.to_thread(_compute_improvements, kernel, audit)",
     "        return await asyncio.to_thread(_compute_improvements, kernel, None)",
     "test_improvements_route_takes_the_audit_from_integritys_shared_run"),
    ("passed audit ignored, own run started",
     "            if audit is None:\n                audit = integrity_app._run_audit()",
     "            audit = integrity_app._run_audit()",
     "test_compute_improvements_uses_a_passed_audit"),
]
