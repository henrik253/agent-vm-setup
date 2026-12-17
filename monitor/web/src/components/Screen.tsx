import { useEffect, useRef, useState } from "react";

const RETRY_AFTER_PROBLEM = 15_000;

/** A VM's desktop, fetched again every `every` milliseconds while it is on screen. */
export function Screen({ vm, width, every }: { vm: string; width: 480 | 960 | 1920; every: number }) {
  const [picture, setPicture] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const holder = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    let current: string | null = null;
    let inView = true;
    const observer = new IntersectionObserver(
      (entries) => {
        inView = entries.some((entry) => entry.isIntersecting);
      },
      { rootMargin: "300px" },
    );
    if (holder.current) observer.observe(holder.current);

    const load = async () => {
      let wait = every;
      if (inView && document.visibilityState === "visible") {
        try {
          const response = await fetch(`/api/vms/${encodeURIComponent(vm)}/screen.jpg?w=${width}`, {
            credentials: "same-origin",
            cache: "no-store",
          });
          if (stopped) return;
          if (response.ok) {
            const next = URL.createObjectURL(await response.blob());
            if (stopped) {
              URL.revokeObjectURL(next);
              return;
            }
            const previous = current;
            current = next;
            setPicture(next);
            setProblem(null);
            if (previous) window.setTimeout(() => URL.revokeObjectURL(previous), 2000);
          } else {
            const body = (await response.json().catch(() => ({}))) as { error?: string };
            setProblem(body.error ?? `the server answered ${response.status}`);
            wait = Math.max(every, RETRY_AFTER_PROBLEM);
          }
        } catch {
          if (stopped) return;
          setProblem("the monitor server does not answer");
          wait = Math.max(every, RETRY_AFTER_PROBLEM);
        }
      }
      if (!stopped) timer = window.setTimeout(() => void load(), wait);
    };
    setPicture(null);
    setProblem(null);
    void load();

    return () => {
      stopped = true;
      window.clearTimeout(timer);
      observer.disconnect();
      if (current) URL.revokeObjectURL(current);
    };
  }, [vm, width, every]);

  return (
    <div className="screen" ref={holder} data-empty={picture ? undefined : true}>
      {picture && <img src={picture} alt={`Desktop of ${vm}`} />}
      {problem && (
        <p className="screen__note">
          {picture ? "No newer picture: " : "No picture: "}
          {problem}.
        </p>
      )}
    </div>
  );
}
