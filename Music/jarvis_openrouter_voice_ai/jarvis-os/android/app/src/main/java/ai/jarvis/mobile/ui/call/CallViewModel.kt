package ai.jarvis.mobile.ui.call

import ai.jarvis.mobile.JarvisApp
import ai.jarvis.mobile.core.CallDraft
import ai.jarvis.mobile.core.call.CallConnectionState
import ai.jarvis.mobile.core.call.CallIntentParser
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
    ChooseContact,
    AskPurpose,
}

/**
 * Owns the purpose-driven app call flow. A Chat command drops a [CallDraft]
 * into the shared container; this view model consumes it, asks only for what
 * is missing, and starts the LiveKit room without a recording prompt.
 */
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

    private val _contactChoices = MutableStateFlow<List<CallContact>>(emptyList())
    val contactChoices: StateFlow<List<CallContact>> = _contactChoices.asStateFlow()

    private val _pendingPurpose = MutableStateFlow("")
    val pendingPurpose: StateFlow<String> = _pendingPurpose.asStateFlow()

    /** A numeric number the Android dialer should open; JARVIS cannot speak on it. */
    private val _dialNumber = MutableStateFlow<String?>(null)
    val dialNumber: StateFlow<String?> = _dialNumber.asStateFlow()

    private val _micRequest = MutableStateFlow(0L)
    val micRequest: StateFlow<Long> = _micRequest.asStateFlow()

    private val _lastInvite = MutableStateFlow<CallInvite?>(null)
    val lastInvite: StateFlow<CallInvite?> = _lastInvite.asStateFlow()

    private val _summary = MutableStateFlow<CallSummary?>(null)
    val summary: StateFlow<CallSummary?> = _summary.asStateFlow()

    private val _lastCallId = MutableStateFlow("")
    val lastCallId: StateFlow<String> = _lastCallId.asStateFlow()

    private var voiceFollowUp: Job? = null
    private var micContinuation: (() -> Unit)? = null

    init {
        refresh()
        observeEvents()
        observeVoiceResults()
        observePendingInvites()
        observePendingCalls()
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
                .onSuccess {
                    _contacts.value = it
                    // The draft may have arrived before contacts were loaded.
                    resolveDraftIfWaiting()
                }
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

    private fun observePendingCalls() {
        viewModelScope.launch {
            app.container.pendingCall.collect { draft ->
                if (draft == null) return@collect
                val consumed = app.container.consumePendingCall() ?: return@collect
                handleDraft(consumed)
            }
        }
    }

    private var unresolvedDraft: CallDraft? = null

    private fun handleDraft(draft: CallDraft) {
        unresolvedDraft = null
        _notice.value = null

        draft.contact?.let {
            acceptContact(it, draft.purpose)
            return
        }

        if (draft.phone.isNotBlank()) {
            _dialNumber.value = draft.phone
            _notice.value = "Opening the phone dialer for ${draft.displayName.ifBlank { draft.phone }}. " +
                "JARVIS can speak only on an app-to-app call."
            return
        }

        if (draft.candidates.isNotEmpty()) {
            offerContacts(draft.candidates, draft.purpose)
            return
        }

        val query = draft.contactQuery.ifBlank { draft.displayName }
        if (query.isBlank()) {
            _notice.value = "Say a contact name or mobile number to start a call."
            return
        }

        if (_contacts.value.isEmpty()) {
            // Contacts may still be loading; retry when refresh completes.
            unresolvedDraft = draft
            return
        }

        val matches = CallIntentParser.bestMatches(query, _contacts.value) { it.name }
        when {
            matches.size == 1 -> acceptContact(matches.first(), draft.purpose)
            matches.size > 1 -> offerContacts(matches, draft.purpose)
            else -> {
                _notice.value = "I could not find \"$query\" in your JARVIS contacts. " +
                    "Add them in Calls, or give me a mobile number."
            }
        }
    }

    private fun resolveDraftIfWaiting() {
        val draft = unresolvedDraft ?: return
        unresolvedDraft = null
        handleDraft(draft)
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
        withMic { startListening() }
    }

    fun cancelVoiceCommand() {
        voiceFollowUp?.cancel()
        app.container.callVoice.cancel()
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        _voiceHeard.value = ""
        _pendingContact.value = null
        _contactChoices.value = emptyList()
        _pendingPurpose.value = ""
        _notice.value = "Voice call flow cancelled."
    }

    fun onMicPermissionResult(granted: Boolean) {
        if (granted) {
            val continuation = micContinuation
            micContinuation = null
            continuation?.invoke()
        } else {
            micContinuation = null
            _notice.value = "Microphone permission is required. Allow it in Android settings, then try again."
        }
    }

    fun consumeDialNumber() {
        _dialNumber.value = null
    }

    private fun withMic(action: () -> Unit) {
        if (hasMicPermission()) {
            action()
            return
        }
        micContinuation = action
        _micRequest.value = _micRequest.value + 1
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
            CallVoiceStage.ChooseContact -> handleContactChoice(spoken)
            CallVoiceStage.AskPurpose -> {
                if (isNegative(spoken)) {
                    resetVoice("Call cancelled.")
                    return
                }
                _pendingPurpose.value = spoken.take(300)
                _voiceStage.value = CallVoiceStage.Idle
                _voicePrompt.value = "Connecting the call."
                startPendingCall()
            }
        }
    }

    private fun handleIdleVoice(spoken: String) {
        val intent = CallIntentParser.parse(spoken)
        if (intent == null || !intent.hasTarget) {
            ask("Say call followed by a contact name or number, for example: call Asha about the schedule.")
            return
        }
        if (intent.phone.isNotBlank()) {
            _dialNumber.value = intent.phone
            resetVoice("Opening the phone dialer. I can speak only on an app-to-app call.")
            return
        }
        val matches = CallIntentParser.bestMatches(intent.contactQuery, _contacts.value) { it.name }
        when {
            matches.size == 1 -> acceptContact(matches.first(), intent.purpose)
            matches.size > 1 -> offerContacts(matches, intent.purpose)
            else -> resetVoice(
                "I don't have ${intent.contactQuery} in your JARVIS contacts. Add them in Calls first.",
            )
        }
    }

    private fun handleContactChoice(spoken: String) {
        val choices = _contactChoices.value
        if (choices.isEmpty()) {
            resetVoice("The contact list was lost. Say call followed by a name.")
            return
        }
        val index = spokenChoiceIndex(spoken)
        if (index != null && index in choices.indices) {
            chooseContact(choices[index])
            return
        }
        val matches = CallIntentParser.bestMatches(spoken, choices) { it.name }
        when {
            matches.size == 1 -> chooseContact(matches.first())
            else -> ask("Which one? " + choices.take(5).joinToString(", ") { it.name } + ".")
        }
    }

    private fun offerContacts(choices: List<CallContact>, purpose: String) {
        _contactChoices.value = choices.take(6)
        _pendingPurpose.value = purpose.trim()
        _voiceStage.value = CallVoiceStage.ChooseContact
        val names = choices.take(4).joinToString(", ") { it.name }
        ask("I found ${choices.size} contacts: $names. Which one?")
    }

    fun chooseContact(contact: CallContact) {
        _contactChoices.value = emptyList()
        acceptContact(contact, _pendingPurpose.value)
    }

    private fun acceptContact(contact: CallContact, purpose: String) {
        _pendingContact.value = contact
        _pendingPurpose.value = purpose.trim()
        if (purpose.isBlank()) {
            _voiceStage.value = CallVoiceStage.AskPurpose
            ask("What is the purpose of the call with ${contact.name}?")
        } else {
            _voiceStage.value = CallVoiceStage.Idle
            _voicePrompt.value = "Connecting to ${contact.name}."
            startPendingCall()
        }
    }

    private fun ask(prompt: String) {
        _voicePrompt.value = prompt
        withMic { speakThenListen(prompt) }
    }

    private fun resetVoice(message: String) {
        voiceFollowUp?.cancel()
        app.container.callVoice.cancel()
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        _contactChoices.value = emptyList()
        _pendingContact.value = null
        _pendingPurpose.value = ""
        _notice.value = message
        speakOnly(message)
    }

    private fun startPendingCall() {
        val contact = _pendingContact.value ?: return
        val purpose = _pendingPurpose.value.trim()
        _voiceStage.value = CallVoiceStage.Idle
        _voicePrompt.value = ""
        startCall(
            label = contact.name,
            subject = purpose,
            contactId = contact.id,
            record = false,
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
        if (!hasMicPermission()) {
            withMic { startCall(label, subject, contactId, record, invite) }
            return
        }
        viewModelScope.launch {
            // No client-side capabilities gate here: it can race the first
            // capabilities fetch and wrongly block a configured backend.
            // /v1/calls/start returns the authoritative 503 + reason.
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
                onFailure = {
                    _voicePrompt.value = ""
                    _notice.value = it.message ?: "Could not start the call"
                },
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
        private val AFFIRM_WORDS = setOf("yes", "yeah", "yep", "sure", "please", "ok", "okay", "అవును", "సరే")
        private val NEGATE_WORDS = setOf("no", "nope", "cancel", "stop", "లేదు", "వద్దు")
        private val ORDINALS = mapOf(
            "first" to 0,
            "one" to 0,
            "1" to 0,
            "second" to 1,
            "two" to 1,
            "2" to 1,
            "third" to 2,
            "three" to 2,
            "3" to 2,
            "fourth" to 3,
            "four" to 3,
            "4" to 3,
        )

        private fun spokenChoiceIndex(text: String): Int? {
            val words = text.lowercase(Locale.US).split(Regex("[^a-z0-9]+"))
            return words.firstNotNullOfOrNull { ORDINALS[it] }
        }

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
