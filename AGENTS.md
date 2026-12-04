# Agent Notes

## Frontend UI (`@ui-sdk/react` + `@ui-sdk/core`)

Before editing or building interactive UI components in `frontend/`, read `frontend/node_modules/@ui-sdk/react/docs/llms.txt` and the specific component doc under `frontend/node_modules/@ui-sdk/react/docs/components/<name>.md`. To build a new custom behavior/primitive, search `frontend/node_modules/@ui-sdk/react/docs/core.md` by heading and read `rendering.md` next to it.

- Import each component from its own entry (e.g. `@ui-sdk/react/dialog`, `@ui-sdk/react/popover`, `@ui-sdk/react/switch`), never from `@ui-sdk/react` root or `@ui-sdk/core/internal/*`.
- Hardware-control and destructive commit actions (pumps, valves, dosing, kill switches, setting writes) MUST carry `data-agent-confirm="<description>"` so the `@ui-sdk/react/agent` bridge requires explicit human approval.
