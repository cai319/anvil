import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api, type StepPacketResponse, type Workflow,
} from "../../../app/api";
import { classifyActionFailure } from "../../../shared/domain/actionOutcomes";
import {
  acceptanceNotice, decisionApproveLabel, decisionCardTitle,
} from "../model/acceptanceStep";
import {
  buildGateSubmission, gateInitialReworkTargets, gateReworkChoices,
  initialManualVerdicts, validateGateSubmission,
  type GateManualVerdict,
} from "../../../shared/domain/gateReview";
import {
  resolveDecisionAuthority,
} from "../../../shared/domain/decisions";
import { useLoader } from "../../../shared/data/useLoader";
import { useMutationGuard } from "../../../shared/data/useMutationGuard";

export type GateReviewPacketModel = ReturnType<typeof useGateReviewPacket>;

export function useGateReviewPacket({
  wid, sid, taskId, onClose, onDone,
}: {
  wid: string;
  sid: string;
  taskId?: string | null;
  onClose: () => void;
  onDone: (workflow: Workflow) => void;
}) {
  const packetLoader = useLoader<StepPacketResponse | null>(
    (signal) => api.getStepPacket(wid, sid, { signal }),
    null,
  );
  const { run: runPacket, reset: resetPacket } = packetLoader;
  const mutation = useMutationGuard();
  // Successful POST /packet/refresh patches the loaded packet without
  // discarding the surrounding response (step/can_decide remain current).
  const [packetOverride, setPacketOverride] = useState<StepPacketResponse | null>(null);

  const [feedback, setFeedback] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [acknowledgeStale, setAcknowledgeStale] = useState(false);
  const [reworkTargets, setReworkTargets] = useState<string[]>([]);
  const [manualVerdicts, setManualVerdicts] = useState<
    Record<string, GateManualVerdict | undefined>
  >({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setPacketOverride(null);
    setError(null);
    resetPacket(null);
    if (!wid || !sid) return;
    void runPacket();
  }, [wid, sid, resetPacket, runPacket]);

  const data = packetOverride ?? packetLoader.state.data;
  const loading = packetLoader.state.loading && !data;
  const loadError = packetLoader.state.error;
  const step = data?.step ?? null;
  const packet = data?.packet ?? null;
  const decisions = data?.decisions ?? [];
  const authority = resolveDecisionAuthority(step, packet);
  const stale = Boolean(data?.can_decide.stale_evidence);
  const isDecision = step?.kind === "decision";
  const acceptanceCopy = acceptanceNotice(step);
  const manualItems = useMemo(
    () => (packet?.acceptance ?? []).filter(
      (item) => item.source === "manual" && item.id),
    [packet],
  );
  const planReview = packet?.plan_review
    && (packet.plan_review.slices?.length ?? 0) > 0
    ? packet.plan_review
    : null;
  const artifact = packet?.artifact ?? null;
  const reworkChoices = useMemo(
    () => gateReworkChoices(step, Boolean(isDecision)),
    [step, isDecision],
  );

  useEffect(() => {
    setManualVerdicts(initialManualVerdicts(manualItems));
  }, [manualItems]);

  useEffect(() => {
    if (step) {
      setReworkTargets(gateInitialReworkTargets(step, Boolean(isDecision)));
    }
  }, [step, isDecision]);

  const updateManualVerdict = useCallback((
    id: string,
    patch: Partial<GateManualVerdict>,
  ) => {
    setManualVerdicts((prev) => ({
      ...prev,
      [id]: {
        status: patch.status ?? prev[id]?.status ?? "",
        evidence_refs: patch.evidence_refs ?? prev[id]?.evidence_refs ?? "",
      },
    }));
  }, []);

  const submit = useCallback(async (approve: boolean) => {
    if (!step) return;
    const validation = validateGateSubmission({
      approve,
      feedback,
      overrideReason,
      isDecision: Boolean(isDecision),
      authority,
      stale,
      acknowledgeStale,
      manualItems,
      manualVerdicts,
    });
    if (validation) {
      setError(validation);
      return;
    }
    setError(null);
    const submission = buildGateSubmission({
      approve,
      feedback,
      overrideReason,
      isDecision: Boolean(isDecision),
      authority,
      stale,
      acknowledgeStale,
      manualItems,
      manualVerdicts,
      packetId: packet?.id,
      reworkTargets,
    });
    const result = await mutation.run("submit", () => {
      if (isDecision) {
        return api.decideWorkflowStep(wid, sid, submission);
      }
      return api.reviewWorkflowStep(
        wid, sid, approve, submission.feedback,
        {
          rework_targets: submission.rework_targets,
          packet_id: submission.packet_id,
          override_reason: submission.override_reason,
          acknowledge_stale: submission.acknowledge_stale,
        });
    });
    if (result.status === "skipped") return;
    if (result.status === "failed") {
      const failure = classifyActionFailure(result.error, { taskId });
      if (failure.severity !== "silent") setError(failure.message);
      return;
    }
    onDone(result.value);
    onClose();
  }, [
    step, feedback, overrideReason, isDecision, authority, stale,
    acknowledgeStale, manualItems, manualVerdicts, packet?.id, reworkTargets,
    mutation, wid, sid, taskId, onDone, onClose,
  ]);

  const refreshPacket = useCallback(async () => {
    if (!data) return;
    setError(null);
    const result = await mutation.run("refresh", () => api.refreshStepPacket(wid, sid));
    if (result.status === "skipped") return;
    if (result.status === "failed") {
      const failure = classifyActionFailure(result.error, { taskId });
      if (failure.severity !== "silent") setError(failure.message);
      return;
    }
    setPacketOverride({
      ...data,
      packet: result.value.packet,
      decisions: result.value.decisions,
    });
    setAcknowledgeStale(false);
  }, [data, mutation, wid, sid, taskId]);

  const retryLoad = useCallback(() => {
    setError(null);
    void runPacket();
  }, [runPacket]);

  return {
    data,
    loading,
    loadError,
    retryLoad,
    step,
    packet,
    decisions,
    authority,
    stale,
    isDecision,
    acceptanceCopy,
    manualItems,
    planReview,
    artifact,
    reworkChoices,
    feedback,
    setFeedback,
    overrideReason,
    setOverrideReason,
    acknowledgeStale,
    setAcknowledgeStale,
    reworkTargets,
    setReworkTargets,
    manualVerdicts,
    updateManualVerdict,
    error,
    busy: mutation.busy,
    refreshBusy: mutation.isBusy("refresh"),
    submitBusy: mutation.isBusy("submit"),
    submit,
    refreshPacket,
    decisionTitle: decisionCardTitle(step),
    decisionApproveLabel: decisionApproveLabel(step),
  };
}
