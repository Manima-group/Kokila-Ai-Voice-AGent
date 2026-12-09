"use client";

import { useEffect, useState } from "react";

import { type DemoInfo, loadDemoInfo } from "@/lib/demo";

export default function DemoBanner() {
  const [info, setInfo] = useState<DemoInfo | null>(null);
  useEffect(() => {
    loadDemoInfo().then(setInfo);
  }, []);
  if (!info?.demo_mode) return null;
  const tel = info.contact.phone.replace(/\s/g, "");
  return (
    <div role="note" className="bg-brand-600 px-4 py-2 text-center text-xs text-white sm:text-sm">
      <span className="font-semibold">Demo application.</span> For the full Kokila platform, contact{" "}
      <a className="font-semibold underline" href={`mailto:${info.contact.email}`}>{info.contact.email}</a> or call the Kokila team on{" "}
      <a className="font-semibold underline" href={`tel:${tel}`}>{info.contact.phone}</a>.
    </div>
  );
}
