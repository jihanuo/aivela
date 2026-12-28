import type { RawSnapshot, VoiceTurn, PresentationState, VoiceContext } from "./contracts"

export function voiceStatus(voice?: VoiceTurn): string {
  if (!voice) return ""
  const reasons = voice.pause_reasons ?? []
  if (voice.hold === "unknown" || reasons.some(r=>r === "unknown_write" || r === "unverified_write")) return "v34.unknown"
  if (voice.hold === "in_flight") return "v34.in_flight"
  if (reasons.some(r=>/takeover|manual|human/.test(r))) return "v34.manual"
  if (reasons.includes("target_changed")) return "v33.blocked"
  if (reasons.includes("review")) return "v33.verify"
  if (voice.hold === "pending") return "v34.pending"
  if (voice.phase === "error") {
    if (voice.error === "transcript_too_long") return "v33.long"
    if (voice.error === "binding_changed") return "v34.targetLost"
    if (voice.error === "voice_unavailable") return "v33.pttBlocked"
    if (voice.error === "connection_lost") return "common.disconnectHint"
    if (voice.error === "consent_required") return "task.awaitingConfirmation"
  }
  if (voice.testing) return "v34.testing"
  if (voice.phase === "recording") return voice.hold === "blocked" ? "v34.blocked" : "voice.listening"
  if (voice.phase && voice.phase !== "idle") return "v34." + voice.phase
  return voice.hold === "blocked" ? "v34.hold" : ""
}

/** Both compact and expanded controls must agree about unresolved writes. */
export function resumeNeedsReview(voice?: VoiceTurn) {
  return voice?.hold === "in_flight" || voiceStatus(voice) === "v34.unknown"
}

export function voiceBusy(v?: VoiceTurn) {
  return !!v && (v.testing || ["binding","recording","finalizing","draft"].includes(v.phase))
}

export function voiceMatches(v: VoiceTurn | undefined, state: PresentationState) {
  return !v?.task_id || !!(state.task?.active && v.task_id === state.task.id && v.revision === state.task.revision)
}

export function boundVoice(raw: RawSnapshot | null) {
  const caps = raw?.capabilities ?? raw?.desktop?.capabilities
  return !!raw?.session_generation && !!caps?.bound_ptt_v1 && !!caps.write_hold_v1 && !!caps.command_receipts_v1
}

export function voiceContext(raw: RawSnapshot | null, state: PresentationState, steering: boolean, draft: boolean): VoiceContext {
  const task = state.task?.active ? state.task : null
  return {
    intent: steering ? "revise" : "enqueue", draft,
    session_generation: raw?.session_generation,
    ...(task && steering ? {task_id:task.id, revision:task.revision} : {}),
  }
}
