import { agentTools, createAgent, registerTools } from "@ui-sdk/react/agent";

type UiAgent = ReturnType<typeof createAgent>;

let bridge: UiAgent | null = null;
let unregisterWebMcp: (() => void) | null = null;

function askPerson(prompt: string): boolean {
  if (typeof window === "undefined" || typeof window.confirm !== "function") return false;
  return window.confirm(`Agent action requires confirmation:\n\n${prompt}`);
}

export function initUiAgent(): UiAgent {
  if (bridge) return bridge;
  bridge = createAgent({
    allow: (step) => (step.confirm ? askPerson(step.confirm) : true),
  });
  if (typeof document !== "undefined") {
    unregisterWebMcp = registerTools(bridge, { allow: () => true });
  }
  if (typeof window !== "undefined") {
    (window as unknown as { __cropSteeringAgent?: UiAgent }).__cropSteeringAgent = bridge;
  }
  return bridge;
}

export function getUiAgent(): UiAgent | null {
  return bridge;
}

export function disposeUiAgentWebMcp(): void {
  unregisterWebMcp?.();
  unregisterWebMcp = null;
}

export { agentTools };
