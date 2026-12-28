# SDETKit Agent Instructions for Claude Code

## Verification Protocol
Before committing code or opening a pull request, run the native SDETKit verification:

1. **Verify Change (Zero Test Regression):**
   ```bash
   python -m sdetkit verify change --working-tree
   ```
   Or invoke the MCP tool `verify_change`. Ensure status is `VERIFIED`.

2. **Fast Quality Gate:**
   ```bash
   python -m sdetkit gate fast
   ```
   Or invoke the MCP tool `gate_fast`. Ensure verdict is `SHIP`.

3. **Assertion Mutation Coverage:**
   ```bash
   python -m sdetkit verify change --working-tree --mutate
   ```
   Or invoke the MCP tool `verify_change` with `mutate` set. A mutant that survives is a changed line no test checks: write the test that checks it.

4. **After Every Fix:**
   ```bash
   python -m sdetkit gate fast
   ```
   Run the gate again after you fix what it reports (formatting, lint, types, tests). Only `SHIP` is a pass: `NOT_RUN` means a check did not run.
