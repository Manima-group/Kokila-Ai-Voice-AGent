// Demo deployments: the API reports whether it is a demo and who to contact for the full application.
export type DemoInfo = { demo_mode: boolean; contact: { email: string; phone: string } };

let cached: DemoInfo | null = null;
let pending: Promise<DemoInfo | null> | null = null;

export function demoInfo(): DemoInfo | null {
  return cached;
}

export function loadDemoInfo(): Promise<DemoInfo | null> {
  if (cached) return Promise.resolve(cached);
  if (!pending) {
    pending = fetch("/api/v1/demo", { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<DemoInfo>) : null))
      .then((d) => (cached = d))
      .catch(() => null)
      .finally(() => {
        pending = null;
      });
  }
  return pending;
}

export function demoMessage(info: DemoInfo | null = cached): string | null {
  if (!info?.demo_mode) return null;
  return `This is a demo version of Kokila, so this action is not available here. For the full application, contact ${info.contact.email} or call the Kokila team on ${info.contact.phone}.`;
}
