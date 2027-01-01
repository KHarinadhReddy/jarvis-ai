package ai.jarvis.mobile.core.voice.wake

/**
 * Debounces raw wake-word model scores into discrete detections.
 *
 * The bundled openWakeWord model emits one score per 80 ms audio chunk. A
 * single noisy frame above the threshold should not wake the assistant, so the
 * gate requires [patience] consecutive frames above the threshold and then
 * ignores further detections for [cooldownMs] so one spoken phrase cannot
 * trigger twice.
 *
 * The threshold/patience/cooldown can be reconfigured between sessions
 * (Balanced vs Sensitive). Callers may also pass a higher [minScore] for a
 * single use, which is how barge-in during loud speech avoids self-triggering.
 */
class WakeWordDecisionGate(
    threshold: Float = DEFAULT_THRESHOLD,
    patience: Int = DEFAULT_PATIENCE,
    cooldownMs: Long = DEFAULT_COOLDOWN_MS,
) {
    private var thresholdValue = threshold
    private var patienceValue = patience
    private var cooldownValue = cooldownMs
    private var consecutive = 0
    private var lastDetectionAt = Long.MIN_VALUE / 4

    val threshold: Float
        @Synchronized get() = thresholdValue

    @Synchronized
    fun configure(threshold: Float, patience: Int, cooldownMs: Long) {
        thresholdValue = threshold
        patienceValue = patience.coerceAtLeast(1)
        cooldownValue = cooldownMs.coerceAtLeast(0)
        consecutive = 0
    }

    @Synchronized
    fun accept(score: Float, nowMs: Long, minScore: Float = thresholdValue): Boolean {
        val effective = maxOf(thresholdValue, minScore)
        if (nowMs - lastDetectionAt < cooldownValue) {
            if (score.isNaN() || score < effective) consecutive = 0
            return false
        }
        if (score.isNaN() || score < effective) {
            consecutive = 0
            return false
        }
        consecutive++
        if (consecutive >= patienceValue.coerceAtLeast(1)) {
            consecutive = 0
            lastDetectionAt = nowMs
            return true
        }
        return false
    }

    @Synchronized
    fun reset() {
        consecutive = 0
        lastDetectionAt = Long.MIN_VALUE / 4
    }

    companion object {
        const val DEFAULT_THRESHOLD = 0.5f
        const val DEFAULT_PATIENCE = 2
        const val DEFAULT_COOLDOWN_MS = 500L

        // Sensitive is the default profile: false wakes are cheap because the
        // service just plays the cue and silently re-arms if no speech follows.
        const val SENSITIVE_THRESHOLD = 0.38f
        const val SENSITIVE_PATIENCE = 1
        const val SENSITIVE_COOLDOWN_MS = 1_200L

        const val BALANCED_THRESHOLD = DEFAULT_THRESHOLD
        const val BALANCED_PATIENCE = DEFAULT_PATIENCE
        const val BALANCED_COOLDOWN_MS = DEFAULT_COOLDOWN_MS
    }
}
