package ai.jarvis.mobile.ui.call

import ai.jarvis.mobile.JarvisApp
import ai.jarvis.mobile.core.call.CallConnectionState
import ai.jarvis.mobile.core.network.CallCapabilities
import ai.jarvis.mobile.core.network.CallContact
import ai.jarvis.mobile.core.network.CallEvent
import ai.jarvis.mobile.core.network.CallInvite
import ai.jarvis.mobile.core.network.CallLog
import ai.jarvis.mobile.core.network.CallRules
import ai.jarvis.mobile.core.network.CallRulesRequest
import ai.jarvis.mobile.core.network.CallStartRequest
import ai.jarvis.mobile.core.network.CallStartResponse
import ai.jarvis.mobile.core.network.CallSummary
import ai.jarvis.mobile.core.voice.SpeechState
import ai.jarvis.mobile.core.voice.VoiceState
import android.Manifest
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import java.util.Locale

enum class CallVoiceStage {
    Idle,
    ConfirmContact,
    AskPurpose,
    ConfirmRecording,
}

class CallViewModel(private val app: JarvisApp) : ViewModel() {

    private val api = app.container.api
    val callManager = app.container.callManager
    val voiceState: StateFlow<VoiceState> = app.container.callVoice.state
    val voicePartial: StateFlow<String> = app.container.callVoice.partial

    private val _capabilities = MutableStateFlow(CallCapabilities())
    val capabilities: StateFlow<CallCapabilities> = _capabilities.asStateFlow()

    private val _rules = MutableStateFlow(CallRules())
    val rules: StateFlow<CallRules> = _rules.asStateFlow()

    private val _contacts = MutableStateFlow<List<CallContact>>(emptyList())
    val contacts: StateFlow<List<CallContact>> = _contacts.asStateFlow()

    private val _history = MutableStateFlow<List<CallLog>>(emptyList())
    val history: StateFlow<List<CallLog>> = _history.asStateFlow()

    private val _events = MutableStateFlow<List<CallEvent>>(emptyList())
    val events: StateFlow<List<CallEvent>> = _events.asStateFlow()

    private val _notice = MutableStateFlow<String?>(null)
    val notice: StateFlow<String?> = _notice.asStateFlow()

    private val _busy = MutableStateFlow(false)
    val busy: StateFlow<Boolean> = _busy.asStateFlow()

    private val _voiceStage = MutableStateFlow(CallVoiceStage.Idle)
    val voiceStage: StateFlow<CallVoiceStage> = _voiceStage.asStateFlow()

    private val _voicePrompt = MutableStateFlow("")
    val voicePrompt: StateFlow<String> = _voicePrompt.asStateFlow()

    private val _voiceHeard = MutableStateFlow("")
    val voiceHeard: StateFlow<String> = _voiceHeard.asStateFlow()

    private val _pendingContact = MutableStateFlow<CallContact?>(null)
    val pendingContact: StateFlow<CallContact?> = _pendingContact.asStateFlow()

    private val _pendingPurpose = MutableStateFlow("")
    val pendingPurpose: StateFlow<String> = _pendingPurpose.asStateFlow()

    private val _pendingRecord = MutableStateFlow(false)
    val pendingRecord: StateFlow<Boolean> = _pendingRecord.asStateFlow()

    private val _lastInvite = MutableStateFlow<CallInvite?>(null)
    val lastInvite: StateFlow<CallInvite?> = _lastInvite.asStateFlow()

    private val _summary = MutableStateFlow<CallSummary?>(null)
    val summary: StateFlow<CallSummary?> = _summary.asStateFlow()

    private val _lastCallId = MutableStateFlow("")
    val lastCallId: StateFlow<String> = _lastCallId.asStateFlow()

    private var voiceFollowUp: Job? = null

    init {
        refresh()
        observeEvents()
        observeVoiceResults()
        observePendingInvites()
    }

    fun refresh() {
        viewModelScope.launch {
            runCatching { api.callCapabilities() }
                .onSuccess { _capabilities.value = it }
                .onFailure { _notice.value = it.message ?: "Could not load call capabilities" }

            runCatching { api.callRules() }
                .onSuccess { _rules.value = it }
                .onFailure { _notice.value = it.message ?: "Could not load call rules" }

            runCatching { api.callContacts() }
                .onSuccess { _contacts.value = it }
                .onFailure { _notice.value = it.message ?: "Could not load contacts" }

            runCatching { api.callHistory() }
                .onSuccess { _history.value = it }
                .onFailure { _notice.value = it.message ?: "Could not load call history" }
        }
    }

    private fun observeEvents() {
        viewModelScope.launch {
            val token = app.container.settingsStore.snapshot().deviceToken.trim()
            if (token.isBlank()) return@launch
            api.callEventStream(token)
                .catch { error ->
                    _notice.value = error.message ?: "Live call events disconnected"
                }
                .collect { event ->
                    if (event.type == "error") {
                        _notice.value = event.text
                        return@collect
                    }
                    if (event.type in setOf("user_speech", "agent_speech", "message", "decision", "recording_status")) {
                        _events.value = (_events.value + event).takeLast(120)
                    }
                    if (event.type in setOf("call_status", "call_end")) {
                        refresh()
                        val callId = _lastCallId.value
                        if (event.type == "call_end" && callId.isNotBlank()) fetchSummary(callId)
                    }
                }
        }
    }

    private fun observeVoiceResults() {
        viewModelScope.launch {
            app.container.callVoice.finalResults.collect { text ->
                handleVoiceInput(text)
            }
        }
        viewModelScope.launch {
            app.container.callVoice.state.collect { state ->
                if (state is VoiceState.Error) _notice.value = state.message
            }
        }
    }

    private fun observePendingInvites() {
        viewModelScope.launch {
            app.container.pendingInvite.collect { invite ->
                if (invite == null) return@collect
                val consumed = app.container.consumePendingInvite() ?: return@collect
                joinInvite(consumed)
            }
        }
    }

    fun toggleScreening() {
        viewModelScope.launch {
            _busy.value = true
            runCatching {
                api.saveCallRules(CallRulesRequest(screeningEnabled = !_rules.value.screeningEnabled))
            }.fold(
                onSuccess = {
                    _rules.value = it
                    _notice.value = if (it.screeningEnabled) {
                        "Inbound screening enabled."
                    } else {
                        "Inbound screening disabled."
                    }
                },
                onFailure = { _notice.value = it.message ?: "Could not save call rules" },
            )
            _busy.value = false
        }
    }

    fun saveContact(name: String, phone: String, approved: Boolean) {
        viewModelScope.launch {
            _busy.value = true
            runCatching {
                api.saveCallContact(CallContact(name = name.trim(), phone = phone.trim(), approved = approved))
            }.fold(
                onSuccess = {
                    _notice.value = "Contact saved: ${it.name}"
                    refresh()
                },
                onFailure = { _notice.value = it.message ?: "Could not save contact" },
            )
            _busy.value = false
        }
    }

    fun startVoiceCommand() {
        voiceFollowUp?.cancel()
        app.container.speech.stop()
        app.container.voice.cancel()
        _notice.value = null
        startListening()
    }

    fun cancelVoiceCommand() {
        voiceFollowUp?.cancel()
        app.container.callVoice.cancel()
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        _voiceHeard.value = ""
        _pendingContact.value = null
        _pendingPurpose.value = ""
        _pendingRecord.value = false
        _notice.value = "Voice call flow cancelled."
    }

    private fun startListening() {
        viewModelScope.launch {
            val language = app.container.settingsStore.snapshot().language
            val tag = if (language.startsWith("te", ignoreCase = true)) "te-IN" else "en-IN"
            app.container.callVoice.start(tag)
        }
    }

    private fun speakThenListen(text: String) {
        voiceFollowUp?.cancel()
        app.container.speech.speak(text)
        voiceFollowUp = viewModelScope.launch {
            try {
                val started = withTimeout(20_000) {
                    app.container.speech.state.first {
                        it is SpeechState.Speaking || it is SpeechState.Error
                    }
                }
                if (started is SpeechState.Error) {
                    _notice.value = started.message
                    return@launch
                }
                val finished = withTimeout(35_000) {
                    app.container.speech.state.first {
                        it is SpeechState.Idle || it is SpeechState.Error
                    }
                }
                if (finished is SpeechState.Error) {
                    _notice.value = finished.message
                    return@launch
                }
                startListening()
            } catch (error: Exception) {
                _notice.value = "Voice prompt failed: ${error.message ?: "unknown error"}"
            }
        }
    }

    private fun speakOnly(text: String) {
        voiceFollowUp?.cancel()
        app.container.speech.speak(text)
    }

    fun handleVoiceInput(text: String) {
        val spoken = text.trim()
        if (spoken.isBlank()) return
        _voiceHeard.value = spoken

        when (_voiceStage.value) {
            CallVoiceStage.Idle -> handleIdleVoice(spoken)
            CallVoiceStage.ConfirmContact -> {
                val contact = _pendingContact.value
                if (contact == null) {
                    resetVoice("The contact was lost. Say call followed by a name.")
                    return
                }
                when {
                    isAffirmative(spoken) -> {
                        _voiceStage.value = CallVoiceStage.AskPurpose
                        ask("Call ${contact.name}. What is the purpose of the call?")
                    }
                    isNegative(spoken) -> resetVoice("Call cancelled.")
                    else -> ask("Please say yes to call ${contact.name}, or no to cancel.")
                }
            }
            CallVoiceStage.AskPurpose -> {
                if (isNegative(spoken)) {
                    resetVoice("Call cancelled.")
                    return
                }
                _pendingPurpose.value = spoken.take(300)
                _voiceStage.value = CallVoiceStage.ConfirmRecording
                ask("Recording is off. Should I record this call? Say yes to record, or no to keep it off.")
            }
            CallVoiceStage.ConfirmRecording -> {
                when {
                    isAffirmative(spoken) -> {
                        _pendingRecord.value = true
                        startPendingCall()
                    }
                    isNegative(spoken) -> {
                        _pendingRecord.value = false
                        startPendingCall()
                    }
                    else -> ask("Please say yes to record, or no to keep recording off.")
                }
            }
        }
    }

    private fun handleIdleVoice(spoken: String) {
        val lowered = spoken.lowercase(Locale.getDefault())
        if (!lowered.contains("call") && !lowered.contains("dial") && !lowered.contains("ring")) {
            ask("Say call followed by a contact name, for example: call Asha.")
            return
        }
        val phrase = CALL_PATTERN.find(spoken)?.groupValues?.get(1).orEmpty()
        if (phrase.isBlank()) {
            ask("Who should I call? Use a name from your J.A.R.V.I.S. contacts.")
            return
        }
        val contact = findContact(phrase)
        if (contact == null) {
            resetVoice("I don't have ${phrase.trim()} in your J.A.R.V.I.S. contacts. Add them first. I cannot dial phone numbers.")
            return
        }
        _pendingContact.value = contact
        _voiceStage.value = CallVoiceStage.ConfirmContact
        ask("Call ${contact.name} through J.A.R.V.I.S.? Say yes to continue or no to cancel.")
    }

    private fun findContact(phrase: String): CallContact? {
        val needle = normalize(phrase)
        if (needle.isBlank()) return null
        val available = _contacts.value
        available.firstOrNull { normalize(it.name) == needle }?.let { return it }
        val words = needle.split(" ").filter { it.length >= 3 }.toSet()
        return available.firstOrNull { contact ->
            val name = normalize(contact.name)
            name.contains(needle) || name.split(" ").any { it.length >= 3 && words.contains(it) }
        }
    }

    private fun ask(prompt: String) {
        _voicePrompt.value = prompt
        speakThenListen(prompt)
    }

    private fun resetVoice(message: String) {
        voiceFollowUp?.cancel()
        app.container.callVoice.cancel()
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        _pendingContact.value = null
        _pendingPurpose.value = ""
        _pendingRecord.value = false
        _notice.value = message
        speakOnly(message)
    }

    private fun startPendingCall() {
        val contact = _pendingContact.value ?: return
        val purpose = _pendingPurpose.value.trim()
        val record = _pendingRecord.value
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        startCall(
            label = contact.name,
            subject = purpose,
            contactId = contact.id,
            record = record,
            invite = true,
        )
    }

    fun startCall(
        label: String,
        subject: String,
        contactId: String? = null,
        record: Boolean = false,
        invite: Boolean = false,
    ) {
        viewModelScope.launch {
            if (!_capabilities.value.livekit) {
                _notice.value = "LiveKit is not configured on the backend. Add LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET."
                return@launch
            }
            if (!hasMicPermission()) {
                _notice.value = "Microphone permission is required before joining the call."
                return@launch
            }
            _busy.value = true
            runCatching {
                val info = api.startCall(
                    CallStartRequest(
                        label = label.trim().ifBlank { "J.A.R.V.I.S. user" },
                        subject = subject.trim(),
                        contactId = contactId,
                        record = record,
                        invite = invite,
                    )
                )
                _events.value = emptyList()
                _summary.value = null
                _lastCallId.value = info.callId
                _lastInvite.value = info.invite
                callManager.connect(info)
                refresh()
                val share = if (info.invite != null) " Share the invite link to connect the other app." else ""
                "Call connected. JARVIS is in the room.$share"
            }.fold(
                onSuccess = { _notice.value = it },
                onFailure = { _notice.value = it.message ?: "Could not start the call" },
            )
            _busy.value = false
        }
    }

    private fun joinInvite(invite: CallInvite) {
        viewModelScope.launch {
            if (invite.token.isBlank() || invite.livekitUrl.isBlank() || invite.roomName.isBlank()) {
                _notice.value = "That invite link is incomplete."
                return@launch
            }
            if (!hasMicPermission()) {
                _notice.value = "Microphone permission is required before joining this invite."
                return@launch
            }
            _busy.value = true
            runCatching {
                val info = CallStartResponse(
                    callId = invite.callId,
                    roomName = invite.roomName,
                    livekitUrl = invite.livekitUrl,
                    token = invite.token,
                    identity = invite.identity,
                    status = "ready",
                    record = invite.record,
                )
                _events.value = emptyList()
                _summary.value = null
                _lastCallId.value = invite.callId
                callManager.connect(info)
                refresh()
                "Joined ${invite.contactName.ifBlank { "app participant" }} through J.A.R.V.I.S."
            }.fold(
                onSuccess = { _notice.value = it },
                onFailure = { _notice.value = it.message ?: "Could not join the invite" },
            )
            _busy.value = false
        }
    }

    private fun hasMicPermission(): Boolean =
        ContextCompat.checkSelfPermission(app, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    fun endCall() {
        viewModelScope.launch {
            val callId = when (val state = callManager.state.value) {
                is CallConnectionState.Connecting -> state.callId
                is CallConnectionState.Connected -> state.callId
                else -> _lastCallId.value
            }
            callManager.disconnect()
            if (callId.isNotBlank()) {
                runCatching { api.endCall(callId) }
                    .onFailure { _notice.value = it.message ?: "Call ended locally; backend update failed" }
                fetchSummary(callId)
            }
            refresh()
        }
    }

    private fun fetchSummary(callId: String) {
        if (_summary.value?.callId == callId && _summary.value?.status == "ended") return
        viewModelScope.launch {
            runCatching { api.callSummary(callId) }
                .onSuccess { _summary.value = it }
                .onFailure { _notice.value = it.message ?: "Could not explain the call" }
        }
    }

    fun setMicEnabled(enabled: Boolean) {
        viewModelScope.launch {
            runCatching { callManager.setMicEnabled(enabled) }
                .onFailure { _notice.value = it.message ?: "Microphone toggle failed" }
        }
    }

    fun dismissNotice() {
        _notice.value = null
    }

    companion object {
        private val CALL_PATTERN = Regex(
            """(?:.*?\b)?(?:call|dial|ring)\s+(.+)""",
            RegexOption.IGNORE_CASE,
        )
        private val AFFIRM_WORDS = setOf("yes", "yeah", "yep", "sure", "please", "ok", "okay", "అవును", "సరే")
        private val NEGATE_WORDS = setOf("no", "nope", "cancel", "stop", "లేదు", "వద్దు")

        private fun normalize(text: String): String =
            text.trim().lowercase(Locale.getDefault()).replace(Regex("[^a-z0-9 ]"), "").replace(Regex("\\s+"), " ")

        private fun isAffirmative(text: String): Boolean {
            val lower = text.trim().lowercase(Locale.getDefault())
            return AFFIRM_WORDS.any { lower == it || lower.contains(it) }
        }

        private fun isNegative(text: String): Boolean {
            val lower = text.trim().lowercase(Locale.getDefault())
            return NEGATE_WORDS.any { lower == it || lower.contains(it) }
        }
    }
}
