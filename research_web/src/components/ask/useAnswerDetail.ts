import { useState } from "react";
import type { AnswerDetail } from "../../api/queries";

const DETAIL_KEY = "tracer.answerDetail";
export const DETAILS: readonly AnswerDetail[] = ["short", "detailed", "agent"];

/** A stored value as an answer mode: one of DETAILS, else Short (nothing stored, or an old/unknown value). */
export function toAnswerDetail(value: string | null): AnswerDetail {
  return DETAILS.find((d) => d === value) ?? "short";
}

/** The Short / Detailed / Agent choice, remembered in this browser only (storage may be blocked: then Short). */
export function useAnswerDetail(): [AnswerDetail, (d: AnswerDetail) => void] {
  const [detail, setDetail] = useState<AnswerDetail>(() => {
    try { return toAnswerDetail(localStorage.getItem(DETAIL_KEY)); } catch { return "short"; }
  });
  const choose = (d: AnswerDetail) => {
    setDetail(d);
    try { localStorage.setItem(DETAIL_KEY, d); } catch { /* private window: just not remembered */ }
  };
  return [detail, choose];
}
