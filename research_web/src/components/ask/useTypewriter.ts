import { useEffect, useRef, useState } from "react";

/** How many characters to show: catches up with `total` a few characters per frame, faster when far behind.
 *  Gemini sends ~14 tokens per piece (measured in step 3): without this the text would jump in blocks. */
export function useTypewriter(total: number): number {
  const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const [shown, setShown] = useState(0);
  const target = useRef(total);
  useEffect(() => { target.current = total; }, [total]);      // the frame loop below reads the latest total
  useEffect(() => {
    if (reduced) return;
    let frame = 0;
    const tick = () => {
      setShown((s) => {
        const behind = target.current - s;
        return behind <= 0 ? s : Math.min(target.current, s + Math.max(2, Math.ceil(behind / 25)));
      });
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [reduced]);
  return reduced ? total : shown;
}
