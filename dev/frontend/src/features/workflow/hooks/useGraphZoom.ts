import { useEffect, useRef, useState } from "react";

/** Start at a readable size. Fit the whole graph only on request. */
export function useGraphZoom(width: number, height: number, maxFit: number) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [fit, setFit] = useState(1);
  const [zoom, setZoom] = useState<number | "fit" | null>(null);
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || !width || !height || typeof ResizeObserver === "undefined") return;
    const update = () => setFit(Math.max(0.3, Math.min(
      maxFit, (el.clientWidth - 8) / width, (el.clientHeight - 8) / height,
    )));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [width, height, maxFit]);

  const scale = zoom === "fit" ? fit : zoom ?? Math.max(1, fit);
  return { wrapRef, scale, setZoom };
}
