import { useEffect, useState } from "react";

// Demo deployments: the API reports whether it is a demo and who to contact for the full application.
// demo_public: the public test demo (shared login, one short test call per person, no payments or account changes).
export type DemoInfo = {
  demo_mode: boolean;
  demo_public?: boolean;
  contact: { email: string; phone: string };
  limits?: { call_seconds: number; person_seconds: number };
};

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

/** Demo info for components; null until loaded (and on non-demo deployments demo_mode is false). */
export function useDemoInfo(): DemoInfo | null {
  const [info, setInfo] = useState<DemoInfo | null>(cached);
  useEffect(() => {
    let live = true;
    loadDemoInfo().then((d) => live && setInfo(d));
    return () => {
      live = false;
    };
  }, []);
  return info;
}

export function isPublicDemo(info: DemoInfo | null = cached): boolean {
  return Boolean(info?.demo_mode && info.demo_public);
}

export function goLiveMessage(info: DemoInfo | null = cached): string {
  const c = info?.contact ?? { email: "business@manima.co.in", phone: "+91 93912 67369" };
  return `To go live with your own account and credentials, contact Manima AI-Tech Solutions at ${c.email} or ${c.phone}.`;
}

const DEVICE_KEY = "kokila.device";

/** A random id for this browser, sent as X-Kokila-Device so the public demo can give each person one test call. */
export function deviceId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    let id = window.localStorage.getItem(DEVICE_KEY);
    if (!id || !/^[A-Za-z0-9-]{16,64}$/.test(id)) {
      id = typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 14)}`;
      window.localStorage.setItem(DEVICE_KEY, id);
    }
    return id;
  } catch {
    return null;
  }
}

export function demoMessage(info: DemoInfo | null = cached): string | null {
  if (!info?.demo_mode) return null;
  if (info.demo_public) return `This is a test demo of Kokila, so this isn't available here. ${goLiveMessage(info)}`;
  return `This is a demo version of Kokila, so this action is not available here. For the full application, contact ${info.contact.email} or call the Kokila team on ${info.contact.phone}.`;
}
