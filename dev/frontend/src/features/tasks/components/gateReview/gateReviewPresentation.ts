export type { GateManualVerdict } from "../../../../shared/domain/gateReview";

export const GATE_MANUAL_VERDICT_OPTIONS = [
  { value: "met", label: "通过" },
  { value: "unmet", label: "未通过" },
  { value: "n.a.", label: "不适用" },
] as const;
