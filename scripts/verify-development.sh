#!/bin/bash
# Offline feedback without a delegated Linux service or browser installation.
set -euo pipefail
.venv/bin/python -m pytest -q tests/test_contracts_v3.py tests/test_prompts_v3.py \
  tests/test_fireworks_auth.py tests/test_fireworks_ci.py tests/test_verification_reuse.py tests/test_research.py \
  tests/test_workspace_semantic.py \
  tests/test_workspace_inference.py::test_credential_boundary \
  tests/test_workspace_inference.py::test_workflow_limits_identity_and_requires_approval
node --test browser/test/canvas-guard.test.mjs
