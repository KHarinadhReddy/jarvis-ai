package ai.jarvis.mobile.core.voice

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import android.util.Log
import ai.jarvis.mobile.JarvisApp
import ai.jarvis.mobile.MainActivity
import ai.jarvis.mobile.R
import ai.jarvis.mobile.core.agent.AgentRuntime
import ai.jarvis.mobile.core.agent.ConfirmationRequest
import ai.jarvis.mobile.core.agent.ConfirmationResponseParser
import ai.jarvis.mobile.core.agent.RuntimeStatus
import ai.jarvis.mobile.core.data.JarvisSettings
import ai.jarvis.mobile.core.data.MessageDao
import ai.jarvis.mobile.core.data.MessageEntity
import ai.jarvis.mobile.core.data.SettingsStore
import ai.jarvis.mobile.core.network.ApiException
import ai.jarvis.mobile.core.voice.Diagnostics
import ai.jarvis.mobile.core.voice.wake.AudioRecordChunkSource
import ai.jarvis.mobile.core.voice.wake.OpenWakeWordEngine
import ai.jarvis.mobile.core.voice.wake.OpenWakeWordPipeline
import ai.jarvis.mobile.core.voice.wake.WakeWordDecisionGate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.coroutineContext

/**
 * Foreground service for hands-free "Hey JARVIS" wake-word listening,
 * command recognition, autonomous execution, and spoken replies.
 *
 * State flow:
 * IDLE → LISTENING_FOR_WAKE → (wake + chime) LISTENING → PROCESSING → SPEAKING
 * → FOLLOW_UP (no wake word needed) → … → LISTENING_FOR_WAKE.
 *
 * Microphone ownership is sequential: the wake-word `AudioRecord` is closed
 * before handing the mic to speech recognition, and reopened only when the
 * wake detector (or barge-in detector during playback) needs it. Saying the
 * wake word while JARVIS is speaking stops the reply immediately.
 */
class VoiceSessionService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val ACTION_START = "ai.jarvis.mobile.VOICE_START"
        const val ACTION_STOP = "ai.jarvis.mobile.VOICE_STOP"
        const val ACTION_LISTEN_NOW = "ai.jarvis.mobile.VOICE_LISTEN_NOW"
        const val EXTRA_FROM_NOTIFICATION = "from_notification"
        private const val NOTIFICATION_ID = 1024
        private const val CHANNEL_ID = JarvisApp.VOICE_CHANNEL

        private const val FIRST_LISTEN_TIMEOUT_MS = 6_000L
        private const val CONFIRM_LISTEN_TIMEOUT_MS = 5_000L
        private const val MAX_CONSECUTIVE_FOLLOW_UPS = 3

        /** Starts the foreground voice session from any app surface. */
        fun start(context: Context) {
            val intent = Intent(context, VoiceSessionService::class.java).apply {
                action = ACTION_START
            }
            runCatching { context.startForegroundService(intent) }
                .onFailure { Log.e("VoiceSession", "Could not start voice session: ${it.message}") }
        }

        /** Sends an explicit stop action to a running (or idle) session. */
        fun stop(context: Context) {
            val intent = Intent(context, VoiceSessionService::class.java).apply {
                action = ACTION_STOP
            }
            runCatching { context.startService(intent) }
                .onFailure { Log.e("VoiceSession", "Could not stop voice session: ${it.message}") }
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var wakeEngine: OpenWakeWordEngine? = null
    private var wakeEngineError: String? = null
    private var wakeSource: AudioRecordChunkSource? = null
    private var voiceRecognizer: VoiceRecognizer? = null
    private var speechController: SpeechController? = null
    private var runtime: AgentRuntime? = null
    private var settingsStore: SettingsStore? = null
    private var messageDao: MessageDao? = null
    private var chime: WakeChime? = null
    private var notificationManager: NotificationManager? = null

    private val stopRequested = AtomicBoolean(false)
    private val listenNowRequested = AtomicBoolean(false)
    private var sessionJob: Job? = null

    /** Job of the runtime execution currently awaiting a result, if any. */
    @Volatile
    private var activeExecutionJob: Job? = null
    private var notificationShown = false
    private var lastNotificationPhase: VoiceSessionPhase? = null
    private var lastDetectedLanguage: String? = null
    private var armedCuePlayed = false

    @Volatile
    private var chimeEnabled = true

    @Volatile
    private var bargeInRequested = false

    @Volatile
    private var pendingClarification: String? = null

    /**
     * Microphone-ownership state machine: IDLE → WAKE_WORD_DETECTED →
     * COMMAND_CAPTURE → SPEECH_PROCESSING → INTENT_ANALYSIS → EXECUTION →
     * RESPONSE → IDLE. Illegal transitions (e.g. capture starting while the
     * wake source is still open) are logged instead of silently competing
     * for the mic.
     */
    private val handoff = AudioHandoffMachine { from, to, detail ->
        val stage = when (to) {
            AudioHandoffState.WAKE_WORD_DETECTED -> Diagnostics.Stage.WAKE_WORD_DETECTED
            AudioHandoffState.COMMAND_CAPTURE -> Diagnostics.Stage.LISTENING_START
            AudioHandoffState.SPEECH_PROCESSING -> Diagnostics.Stage.RECOGNITION_END
            AudioHandoffState.INTENT_ANALYSIS -> Diagnostics.Stage.AGENT_ROUTE
            AudioHandoffState.EXECUTION -> Diagnostics.Stage.ACTION_EXECUTE
            AudioHandoffState.RESPONSE -> Diagnostics.Stage.TTS_START
            AudioHandoffState.IDLE -> Diagnostics.Stage.COMMAND_COMPLETE
        }
        val illegal = detail.startsWith("illegal:")
        Diagnostics.mark(
            null,
            if (illegal) Diagnostics.Stage.COMMAND_FAILED else stage,
            "handoff $from -> $to${if (detail.isNotBlank()) " ($detail)" else ""}",
            mapOf("illegal" to illegal.toString()),
        )
    }

    // ---- Public state exposed to UI ----

    enum class VoiceSessionPhase {
        IDLE,
        LISTENING_FOR_WAKE,
        WAKE_DETECTED,
        LISTENING,
        RECOGNIZING,
        /** The mic has been released and the transcript is complete. */
        SPEECH_PROCESSING,
        /** Intent analysis has produced a routing decision. */
        INTENT_ANALYSIS,
        PROCESSING,
        EXECUTING,
        AWAITING_CONFIRMATION,
        SPEAKING,
        FOLLOW_UP,
        ERROR,
    }

    data class VoiceSessionState(
        val phase: VoiceSessionPhase = VoiceSessionPhase.IDLE,
        val message: String = "",
        val lastCommand: String? = null,
        val lastReply: String? = null,
        val active: Boolean = false,
    )

    private val _state = MutableStateFlow(VoiceSessionState())
    val state: StateFlow<VoiceSessionState> = _state.asStateFlow()

    private fun publish(phase: VoiceSessionPhase, message: String, active: Boolean = phase != VoiceSessionPhase.IDLE) {
        updateState(_state.value.copy(phase = phase, message = message, active = active))
    }

    private fun updateState(next: VoiceSessionState) {
        _state.value = next
        val app = application as? JarvisApp
        app?.container?.voiceSessionState?.value = next
        if (notificationShown && next.phase != lastNotificationPhase) {
            lastNotificationPhase = next.phase
            updateNotification(next.message.ifBlank { next.phase.name })
        }
    }

    // ---- Lifecycle ----

    override fun onCreate() {
        super.onCreate()
        val app = application as JarvisApp
        val container = app.container
        settingsStore = container.settingsStore
        runtime = container.runtime
        speechController = container.speech
        messageDao = container.database.messageDao()
        chime = container.chime
        // A private recognizer keeps the hands-free session isolated from the
        // chat screen's recognizer so a command is never handled twice.
        voiceRecognizer = runCatching { VoiceRecognizer(applicationContext, container.api) }
            .onFailure { Log.e("VoiceSession", "Recognizer init failed: ${it.message}") }
            .getOrNull()
        wakeEngine = runCatching { OpenWakeWordEngine(this) }
            .onFailure {
                wakeEngineError = it.message ?: "Wake-word models could not be loaded"
                Log.e("VoiceSession", "Wake engine init failed: ${it.message}")
            }
            .getOrNull()
        wakeSource = AudioRecordChunkSource()
        notificationManager = getSystemService(NotificationManager::class.java)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action ?: ACTION_START
        when (action) {
            ACTION_STOP -> {
                (application as? JarvisApp)?.container?.markHandsFree(false)
                val wasActive = sessionJob?.isActive == true || _state.value.active
                stopVoiceSession()
                if (wasActive && chimeEnabled) chime?.play(ChimeSynth.Kind.CANCEL)
                stopSelf()
            }
            ACTION_LISTEN_NOW -> {
                listenNowRequested.set(true)
                if (sessionJob?.isActive != true) startVoiceSession()
            }
            else -> startVoiceSession()
        }
        return START_STICKY
    }

    override fun onDestroy() {
        // Keep a terminal ERROR visible in the UI after the service shuts down.
        val keepError = _state.value.phase == VoiceSessionPhase.ERROR
        stopVoiceSession(resetState = !keepError, stopChime = false)
        scope.cancel()
        runCatching { voiceRecognizer?.destroy() }
        runCatching { wakeEngine?.close() }
        runCatching { wakeSource?.close() }
        super.onDestroy()
    }

    // ---- Public control ----

    private fun startVoiceSession() {
        if (sessionJob?.isActive == true) return
        stopRequested.set(false)
        listenNowRequested.set(false)
        pendingClarification = null
        bargeInRequested = false
        armedCuePlayed = false
        // Promote to foreground BEFORE touching the microphone (Android 12+).
        // Even early failures must call startForeground once the service was
        // started with startForegroundService, otherwise Android kills the app.
        try {
            startForegroundWithNotification("Starting…")
        } catch (error: Exception) {
            Log.e("VoiceSession", "Could not start foreground: ${error.message}")
            updateState(
                VoiceSessionState(
                    phase = VoiceSessionPhase.ERROR,
                    message = "Could not start voice session: ${error.message ?: "foreground service blocked"}",
                    active = false,
                ),
            )
            (application as? JarvisApp)?.container?.markHandsFree(false)
            runCatching { stopSelf() }
            return
        }
        if (!checkMicPermission()) {
            failStart("Microphone permission not granted. Enable it in Settings.")
            return
        }
        if (wakeEngine == null) {
            failStart("Wake word model unavailable: ${wakeEngineError ?: "could not load models"}")
            return
        }
        publish(VoiceSessionPhase.LISTENING_FOR_WAKE, "Starting…", active = true)
        sessionJob = scope.launch { sessionLoop() }
    }

    private fun failStart(message: String) {
        Log.e("VoiceSession", "Voice session failed to start: $message")
        (application as? JarvisApp)?.container?.markHandsFree(false)
        updateState(
            VoiceSessionState(
                phase = VoiceSessionPhase.ERROR,
                message = message,
                active = false,
            ),
        )
        stopVoiceSession(resetState = false)
        if (chimeEnabled) chime?.play(ChimeSynth.Kind.ERROR)
        runCatching { stopSelf() }
    }

    private fun stopVoiceSession(resetState: Boolean = true, stopChime: Boolean = true) {
        stopRequested.set(true)
        listenNowRequested.set(false)
        // Cancel any in-flight runtime execution first so pending planning,
        // confirmation, or multi-task work stops instead of running on after
        // the user pressed Stop.
        activeExecutionJob?.cancel()
        activeExecutionJob = null
        sessionJob?.cancel()
        sessionJob = null
        runCatching { voiceRecognizer?.cancel() }
        runCatching { speechController?.stop() }
        if (stopChime) runCatching { chime?.stop() }
        closeWake()
        notificationShown = false
        lastNotificationPhase = null
        runCatching { stopForeground(true) }
        if (resetState) {
            updateState(VoiceSessionState(phase = VoiceSessionPhase.IDLE, active = false))
        }
    }

    private fun checkMicPermission(): Boolean =
        checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED

    // ---- Main hands-free loop ----

    private suspend fun sessionLoop() {
        while (!stopRequested.get()) {
            try {
                sessionCycle()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                Diagnostics.logError("voice-session", Diagnostics.Stage.COMMAND_FAILED, error, mapOf("phase" to "sessionCycle"))
                Log.e("VoiceSession", "Session cycle failed: ${error.message}")
                publish(VoiceSessionPhase.ERROR, error.message ?: "Voice session error")
                closeWake()
                delay(600)
            }
        }
    }

    /**
     * One wake → listen → execute → reply → follow-up cycle. Returns when the
     * assistant is ready to wait for the wake word again.
     */
    private suspend fun sessionCycle() {
        val engine = wakeEngine
        if (engine == null) {
            publish(VoiceSessionPhase.ERROR, wakeEngineError ?: "Wake word engine unavailable")
            delay(1_000)
            return
        }
        pendingClarification = null
        // A previous cycle may have ended mid-capture (silence, cancel);
        // start each cycle from a known microphone-ownership state.
        handoff.reset("new cycle")
        val settings = currentSettings()
        chimeEnabled = settings.wakeChimeEnabled
        configureEngine(engine, settings)
        if (!armedCuePlayed) {
            armedCuePlayed = true
            // Cue once per session start so the user knows JARVIS is armed
            // before the wake word is spoken.
            if (chimeEnabled) playChime(ChimeSynth.Kind.ARMED)
        }
        if (!openWake()) {
            publish(VoiceSessionPhase.ERROR, "Microphone is busy. Retrying…")
            delay(800)
            return
        }
        engine.reset()
        publish(VoiceSessionPhase.LISTENING_FOR_WAKE, "Listening for \"Hey JARVIS\"…")

        val trigger = awaitWakeTrigger()
        closeWake()
        if (stopRequested.get() || trigger == WakeTrigger.STOP) return

        if (trigger == WakeTrigger.WAKE) {
            handoff.transition(AudioHandoffState.WAKE_WORD_DETECTED, "wake word")
            publish(VoiceSessionPhase.WAKE_DETECTED, "Hey JARVIS")
            playCueIfEnabled(ChimeSynth.Kind.WAKE)
            // Let the room settle after the cue before opening the recognizer.
            delay(70)
        } else {
            // Notification "Talk now": listen immediately without the cue.
            // listenOnce publishes the honest "Preparing microphone…" phase.
        }

        var heard = listenOnce(FIRST_LISTEN_TIMEOUT_MS, VoiceSessionPhase.LISTENING)
        var followUps = 0
        while (!stopRequested.get() && heard != null) {
            val cleaned = WakePhraseStripper.strip(heard.text)
            if (cleaned.isBlank()) break
            val commandText = pendingClarification?.let { goal ->
                pendingClarification = null
                "$goal The user clarified: $cleaned"
            } ?: cleaned
            val outcome = handleCommand(commandText, heard.language, displayText = cleaned)
            if (stopRequested.get()) break
            if (outcome.bargedIn) {
                // User interrupted JARVIS with the wake word: cue and listen again.
                pendingClarification = null
                publish(VoiceSessionPhase.WAKE_DETECTED, "Hey JARVIS")
                playCueIfEnabled(ChimeSynth.Kind.WAKE)
                delay(70)
                heard = listenOnce(FIRST_LISTEN_TIMEOUT_MS, VoiceSessionPhase.LISTENING)
                continue
            }
            val window = VoiceEndpointing.followUpWindowMs(
                configuredMs = currentSettings().followUpWindowMs,
                followUpsDone = followUps,
                maxFollowUps = MAX_CONSECUTIVE_FOLLOW_UPS,
            )
            if (window <= 0) break
            followUps++
            playCueIfEnabled(ChimeSynth.Kind.FOLLOW_UP)
            val next = listenOnce(window.toLong(), VoiceSessionPhase.FOLLOW_UP)
            if (next == null) break // silence → silent re-arm to wake
            heard = next
        }
        closeWake()
    }

    private fun configureEngine(engine: OpenWakeWordEngine, settings: JarvisSettings) {
        if (settings.wakeSensitivity.equals("balanced", ignoreCase = true)) {
            engine.configure(
                threshold = WakeWordDecisionGate.BALANCED_THRESHOLD,
                patience = WakeWordDecisionGate.BALANCED_PATIENCE,
                cooldownMs = WakeWordDecisionGate.BALANCED_COOLDOWN_MS,
            )
        } else {
            engine.configure(
                threshold = WakeWordDecisionGate.SENSITIVE_THRESHOLD,
                patience = WakeWordDecisionGate.SENSITIVE_PATIENCE,
                cooldownMs = WakeWordDecisionGate.SENSITIVE_COOLDOWN_MS,
            )
        }
    }

    private enum class WakeTrigger { WAKE, LISTEN_NOW, STOP }

    /** Blocks on the wake-word source until a detection, "Talk now", or stop. */
    private suspend fun awaitWakeTrigger(): WakeTrigger {
        val source = wakeSource ?: return WakeTrigger.STOP
        val engine = wakeEngine ?: return WakeTrigger.STOP
        val buffer = ShortArray(OpenWakeWordPipeline.CHUNK_SAMPLES)
        var readErrors = 0
        while (!stopRequested.get()) {
            if (listenNowRequested.getAndSet(false)) return WakeTrigger.LISTEN_NOW
            val read = try {
                source.read(buffer)
            } catch (error: Exception) {
                -1
            }
            if (read < 0) {
                readErrors++
                if (readErrors >= 8) {
                    closeWake()
                    if (stopRequested.get()) return WakeTrigger.STOP
                    if (!openWake()) {
                        publish(VoiceSessionPhase.ERROR, "Microphone unavailable. Retrying…")
                        delay(700)
                    } else {
                        engine.reset()
                        publish(VoiceSessionPhase.LISTENING_FOR_WAKE, "Listening for \"Hey JARVIS\"…")
                    }
                    readErrors = 0
                } else {
                    delay(30)
                }
                continue
            }
            readErrors = 0
            if (read < OpenWakeWordPipeline.CHUNK_SAMPLES) continue
            if (engine.accept(buffer, System.currentTimeMillis()).detected) {
                return WakeTrigger.WAKE
            }
        }
        return WakeTrigger.STOP
    }

    // ---- Command handling ----

    private data class VoiceInput(val text: String, val language: String)

    private data class InteractionOutcome(
        val bargedIn: Boolean = false,
    )

    /**
     * Releases the wake mic, listens once (chime/follow-up window), and returns
     * the stripped transcript plus its resolved language. Never leaves the wake
     * source open, because speech recognition needs exclusive microphone access.
     */
    private suspend fun listenOnce(timeoutMs: Long, phase: VoiceSessionPhase): VoiceInput? {
        val recognizer = voiceRecognizer ?: return null
        // The wake-word AudioRecord must be fully closed before the command
        // recognizer opens the mic; closeWake() enforces that ownership.
        closeWake()
        if (handoff.state == AudioHandoffState.RESPONSE) {
            handoff.transition(AudioHandoffState.IDLE, "follow-up listen")
        }
        if (!handoff.transition(AudioHandoffState.COMMAND_CAPTURE, "listenOnce")) {
            // Never open the recognizer while the state machine is stuck in a
            // stale stage: reset to IDLE and enter capture cleanly.
            handoff.reset("listen recovery")
            handoff.transition(AudioHandoffState.COMMAND_CAPTURE, "listenOnce recovery")
        }
        if (phase != VoiceSessionPhase.FOLLOW_UP) {
            publish(phase, "Preparing microphone…")
        }
        val language = currentLanguageSetting()
        // The recognizer is not listening until it confirms the microphone is
        // actually open. Announce "Listening…" only from that callback.
        val result = try {
            recognizer.listenOnce(language, timeoutMs, onReady = {
                if (!stopRequested.get() && phase != VoiceSessionPhase.FOLLOW_UP) {
                    publish(phase, "Listening…")
                }
            })
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            VoiceInputResult.Failed(error.message ?: "Speech recognition failed")
        }
        return when (result) {
            is VoiceInputResult.Text -> {
                lastDetectedLanguage = result.language.takeIf { it.isNotBlank() }
                val text = WakePhraseStripper.strip(result.text)
                if (text.isBlank()) null else VoiceInput(text, result.language)
            }

            VoiceInputResult.NoSpeech -> null

            is VoiceInputResult.Failed -> {
                if (phase == VoiceSessionPhase.LISTENING || phase == VoiceSessionPhase.FOLLOW_UP) {
                    publish(VoiceSessionPhase.ERROR, result.message)
                    playCueIfEnabled(ChimeSynth.Kind.ERROR)
                    delay(350)
                }
                null
            }
        }
    }

    private suspend fun handleCommand(
        command: String,
        inputLanguage: String,
        displayText: String = command,
    ): InteractionOutcome {
        val rt = runtime ?: return InteractionOutcome()
        val settings = currentSettings()
        chimeEnabled = settings.wakeChimeEnabled
        bargeInRequested = false

        // Transcript is complete: the mic has been released and we move on to
        // analysis → execution → response.
        handoff.transition(AudioHandoffState.SPEECH_PROCESSING, "transcript ready")
        publish(VoiceSessionPhase.SPEECH_PROCESSING, "Transcript complete: $displayText")
        handoff.transition(AudioHandoffState.INTENT_ANALYSIS, "routing")
        publish(VoiceSessionPhase.INTENT_ANALYSIS, "Analyzing intent: $displayText")

        // Recognizing phase - speech has been recognized, now processing
        publish(VoiceSessionPhase.RECOGNIZING, "Recognized: $displayText")
        Diagnostics.mark("voice-session", Diagnostics.Stage.COMMAND_RECEIVED, "Command received: $displayText", mapOf("lang" to inputLanguage))
        
        // Processing phase - routing decision
        publish(VoiceSessionPhase.PROCESSING, "Processing…")
        Diagnostics.mark("voice-session", Diagnostics.Stage.AGENT_ROUTE, "Routing command")
        
        // Persist the spoken turn to Room so the chat history updates and the
        // model gets the same recent context as typed chat.
        val dao = messageDao
        val history = try {
            dao?.insert(MessageEntity(role = "user", content = displayText))
            dao?.recent(24)?.reversed().orEmpty()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            Log.w("VoiceSession", "Could not save voice command: ${error.message}")
            emptyList()
        }
        
        // Executing phase - running the action
        publish(VoiceSessionPhase.EXECUTING, "Executing…")
        Diagnostics.mark("voice-session", Diagnostics.Stage.ACTION_EXECUTE, "Executing action")
        
        handoff.transition(AudioHandoffState.EXECUTION, "runtime")
        val executionJob = coroutineContext[Job]
        activeExecutionJob = executionJob
        val result = try {
            rt.execute(command, history = history, confirm = ::voiceConfirm)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            handleRuntimeError(error)
        } finally {
            if (activeExecutionJob === executionJob) activeExecutionJob = null
        }
        
        // If the user barged in while a confirmation prompt was playing, drop
        // the cancelled acknowledgement and listen right away.
        if (bargeInRequested) {
            handoff.reset("barge-in")
            return InteractionOutcome(bargedIn = true)
        }

        val reply = result.message.trim()
        if (reply.isNotEmpty()) {
            try {
                dao?.insert(MessageEntity(role = "assistant", content = reply))
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                Log.w("VoiceSession", "Could not save voice reply: ${error.message}")
            }
        }
        updateState(_state.value.copy(lastReply = reply.take(600)))
        var barged = false
        handoff.transition(AudioHandoffState.RESPONSE, "speaking reply")
        if (reply.isNotBlank()) {
            val replyLanguage = VoiceLanguage.replyLanguage(
                setting = settings.language,
                detected = lastDetectedLanguage ?: inputLanguage,
                replyText = reply,
            )
            barged = speakInterruptible(reply, replyLanguage)
        }
        if (!barged && result.status == RuntimeStatus.NEEDS_CLARIFICATION) {
            pendingClarification = command
        }
        handoff.transition(AudioHandoffState.IDLE, "cycle complete")
        Diagnostics.endInteraction("voice-session", result.status == RuntimeStatus.COMPLETED)
        return InteractionOutcome(bargedIn = barged)
    }

    /**
     * Speaks [text] while keeping wake-word detection alive for barge-in.
     * Returns true when the user interrupted with the wake word (speech was
     * stopped). The microphone is always closed before returning.
     */
    private suspend fun speakInterruptible(text: String, language: String): Boolean {
        val speech = speechController ?: return false
        val settings = currentSettings()
        if (!settings.ttsEnabled) return false
        bargeInRequested = false
        var micOpen = settings.bargeInEnabled && openWake()
        if (micOpen) wakeEngine?.reset()

        publish(VoiceSessionPhase.SPEAKING, "Speaking…")
        speech.speak(text, language)

        val startedAt = SystemClock.elapsedRealtime()
        var sawActive = false
        var barged = false
        val buffer = ShortArray(OpenWakeWordPipeline.CHUNK_SAMPLES)
        try {
            while (SystemClock.elapsedRealtime() - startedAt < VoiceEndpointing.MAX_PLAYBACK_MS) {
                if (stopRequested.get()) {
                    speech.stop()
                    break
                }
                val elapsed = SystemClock.elapsedRealtime() - startedAt
                if (micOpen) {
                    val read = try {
                        wakeSource?.read(buffer) ?: -1
                    } catch (error: Exception) {
                        -1
                    }
                    if (read == OpenWakeWordPipeline.CHUNK_SAMPLES) {
                        if (VoiceEndpointing.shouldCheckBargeIn(elapsed, VoiceEndpointing.BARGE_IN_GUARD_MS)) {
                            val result = wakeEngine?.accept(
                                buffer,
                                System.currentTimeMillis(),
                                extraMargin = VoiceEndpointing.BARGE_IN_MARGIN,
                            )
                            if (result?.detected == true) {
                                // Silence playback immediately on barge-in.
                                speech.stop()
                                barged = true
                                break
                            }
                        }
                    } else if (read < 0) {
                        // Microphone dropped during playback: keep waiting for
                        // speech to finish, just without barge-in detection.
                        micOpen = false
                        closeWake()
                    }
                } else {
                    delay(60)
                }
                val speechState = speech.state.value
                if (speechState is SpeechState.Speaking || speechState is SpeechState.Preparing) {
                    sawActive = true
                }
                if (VoiceEndpointing.playbackFinished(
                        sawActive = sawActive,
                        state = speechState,
                        elapsedMs = SystemClock.elapsedRealtime() - startedAt,
                    )
                ) {
                    break
                }
            }
        } finally {
            closeWake()
        }

        if (barged) {
            speech.stop()
            bargeInRequested = true
            Log.d("VoiceSession", "Barge-in detected; stopped speaking")
            return true
        }
        val finalState = speech.state.value
        if (VoiceEndpointing.shouldStopSpeech(barged, sawActive, finalState)) {
            speech.stop()
        }
        return false
    }

    private suspend fun voiceConfirm(request: ConfirmationRequest): Boolean {
        val settings = currentSettings()
        val prompt = request.prompt.ifBlank {
            "This action needs confirmation. ${request.description}. Proceed?"
        }
        val language = VoiceLanguage.acknowledgementLanguage(settings.language, lastDetectedLanguage)
        
        // Awaiting confirmation phase
        publish(VoiceSessionPhase.AWAITING_CONFIRMATION, prompt)
        Diagnostics.mark("voice-session", Diagnostics.Stage.COMMAND_RECEIVED, "Awaiting confirmation: ${request.description}")
        handoff.transition(AudioHandoffState.RESPONSE, "confirmation prompt")

        val interrupted = speakInterruptible(prompt, language)
        if (interrupted) return false
        // Let the user know the mic is open for the yes/no answer.
        playCueIfEnabled(ChimeSynth.Kind.LISTENING)
        val answer = listenOnce(CONFIRM_LISTEN_TIMEOUT_MS, VoiceSessionPhase.LISTENING)
        // listenOnce leaves the handoff in COMMAND_CAPTURE; return to the
        // execution stage so the resumed runtime continues cleanly.
        if (!handoff.transition(AudioHandoffState.EXECUTION, "confirmation answer")) {
            handoff.reset("confirmation answer")
        }
        val approved = answer != null && ConfirmationResponseParser.parse(answer.text) == true
        if (!approved) {
            val cancelText = if (language == VoiceLanguage.TELUGU) "సరే, రద్దు చేశాను." else "Okay, cancelled."
            handoff.transition(AudioHandoffState.RESPONSE, "confirmation cancelled")
            val barged = speakInterruptible(cancelText, language)
            if (barged) bargeInRequested = true
        }
        return approved
    }

    // ---- Microphone ownership ----

    private suspend fun openWake(): Boolean {
        val source = wakeSource ?: return false
        repeat(3) { attempt ->
            if (source.open()) return true
            if (attempt < 2) delay(150)
        }
        return false
    }

    private fun closeWake() {
        runCatching { wakeSource?.close() }
    }

    private suspend fun playCueIfEnabled(kind: ChimeSynth.Kind) {
        val enabled = currentSettings().wakeChimeEnabled
        chimeEnabled = enabled
        if (enabled) playChime(kind)
    }

    private suspend fun playChime(kind: ChimeSynth.Kind) {
        try {
            chime?.playAndWait(kind)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            Log.d("VoiceSession", "Chime unavailable: ${error.message}")
        }
    }

    // ---- Settings & errors ----

    private suspend fun currentSettings(): JarvisSettings =
        runCatching { settingsStore?.snapshot() }.getOrNull() ?: JarvisSettings()

    private suspend fun currentLanguageSetting(): String = currentSettings().language

    private fun handleRuntimeError(error: Exception): ai.jarvis.mobile.core.agent.RuntimeResult {
        val message = when (error) {
            is ApiException -> when {
                error.code == 429 && !error.message.isNullOrBlank() -> error.message!!
                error.code == 429 -> "The AI service is rate-limited. Try again shortly."
                error.code == 413 && !error.message.isNullOrBlank() -> error.message!!
                error.code == 413 -> "The request was too large for the AI model. Try a shorter command."
                error.code == 402 && !error.message.isNullOrBlank() -> error.message!!
                error.code == 402 -> "The selected model needs paid credits."
                error.code in listOf(401, 403) && !error.message.isNullOrBlank() -> error.message!!
                error.code in listOf(401, 403) -> "The backend rejected the device credentials. Check the pairing token."
                else -> error.message ?: "Backend error"
            }

            else -> error.message ?: "Unexpected failure"
        }
        return ai.jarvis.mobile.core.agent.RuntimeResult(
            status = RuntimeStatus.FAILED,
            message = message,
            route = "error",
        )
    }

    // ---- Foreground notification ----

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = notificationManager ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Voice sessions",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Shown only while a hands-free voice session is active"
        }
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(text: String): Notification {
        ensureChannel()
        val stopIntent = Intent(this, VoiceSessionService::class.java).apply {
            action = ACTION_STOP
            putExtra(EXTRA_FROM_NOTIFICATION, true)
        }
        val stopPendingIntent = PendingIntent.getService(
            this, 0, stopIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val listenIntent = Intent(this, VoiceSessionService::class.java).apply {
            action = ACTION_LISTEN_NOW
        }
        val listenPendingIntent = PendingIntent.getService(
            this, 1, listenIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val contentIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
        }
        val contentPendingIntent = PendingIntent.getActivity(
            this, 0, contentIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_jarvis)
            .setContentTitle("JARVIS Voice Session")
            .setContentText(text.take(90))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .setContentIntent(contentPendingIntent)
            .addAction(
                Notification.Action.Builder(
                    android.R.drawable.ic_media_pause, "Stop", stopPendingIntent,
                ).build(),
            )
            .addAction(
                Notification.Action.Builder(
                    android.R.drawable.ic_btn_speak_now, "Talk now", listenPendingIntent,
                ).build(),
            )
            .build()
    }

    private fun startForegroundWithNotification(text: String) {
        ensureChannel()
        val notification = buildNotification(text)
        val fgsType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        } else {
            0
        }
        notificationShown = true
        lastNotificationPhase = null
        startForeground(NOTIFICATION_ID, notification, fgsType)
    }

    private fun updateNotification(text: String) {
        val manager = notificationManager ?: return
        if (!notificationShown) return
        runCatching { manager.notify(NOTIFICATION_ID, buildNotification(text)) }
    }
}
