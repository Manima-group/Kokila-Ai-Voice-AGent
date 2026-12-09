"use client";

import { useEffect, useState } from "react";

import { api, hasSession } from "@/lib/api";
import { useDemoInfo } from "@/lib/demo";

type Allowance = { demo_public: boolean; pool_empty?: boolean; pool_low?: boolean };

export default function DemoBanner() {
  const info = useDemoInfo();
  const [pool, setPool] = useState<"ok" | "low" | "empty">("ok");
  const isPublic = Boolean(info?.demo_mode && info.demo_public);

  useEffect(() => {
    if (!isPublic) return;
    const check = () => {
      if (!hasSession()) return;
      api<Allowance>("/calls/test/allowance")
        .then((a) => setPool(a.pool_empty ? "empty" : a.pool_low ? "low" : "ok"))
        .catch(() => undefined);
    };
    check();
    const t = window.setInterval(check, 30000);
    return () => window.clearInterval(t);
  }, [isPublic]);

  if (!info?.demo_mode) return null;
  const tel = info.contact.phone.replace(/\s/g, "");
  const contact = (
    <>
      <a className="font-semibold underline" href={`mailto:${info.contact.email}`}>{info.contact.email}</a> or{" "}
      <a className="font-semibold underline" href={`tel:${tel}`}>{info.contact.phone}</a>
    </>
  );
  if (!isPublic) {
    return (
      <div role="note" className="bg-brand-600 px-4 py-2 text-center text-xs text-white sm:text-sm">
        <span className="font-semibold">Demo application.</span> For the full Kokila platform, contact {contact}.
      </div>
    );
  }
  const tone = pool === "empty" ? "bg-red-600" : pool === "low" ? "bg-amber-500" : "bg-brand-600";
  const seconds = info.limits?.person_seconds ?? 60;
  return (
    <div role="note" className={`${tone} px-4 py-2 text-center text-xs text-white sm:text-sm`}>
      <span className="font-semibold">Test demo application.</span>{" "}
      {pool === "empty"
        ? "The demo credits are used up, so new test calls are paused. "
        : pool === "low"
          ? `Demo credits are running low. Each visitor can try one test call of up to ${seconds} seconds. `
          : `Each visitor can try one test call of up to ${seconds} seconds. `}
      To go live with your own account and credentials, contact Manima AI-Tech Solutions at {contact}.
    </div>
  );
}
