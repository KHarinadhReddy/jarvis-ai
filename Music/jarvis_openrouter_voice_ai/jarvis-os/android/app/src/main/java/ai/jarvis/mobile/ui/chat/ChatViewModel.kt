package ai.jarvis.mobile.ui.chat

import ai.jarvis.mobile.JarvisApp
import ai.jarvis.mobile.core.CallDraft
import ai.jarvis.mobile.core.call.CallIntentParser
import ai.jarvis.mobile.core.data.JarvisSettings
import ai.jarvis.mobile.core.data.MessageEntity
import ai.jarvis.mobile.core.network.ApiException
import ai.jarvis.mobile.core.network.CallContact
import ai.jarvis.mobile.core.system.ToolOutcome
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class PendingAction(val tool: String, val label: String)

data class ChatUiState(
    val streamingText: String = "",
    val status: String? = null,
    val busy: Boolean = false,
    val error: String? = null,
    val pending: PendingAction? = null,
    val listening: Boolean = false,
    val listenLanguage: String = "en-IN",
)

class ChatViewModel(private val app: JarvisApp) : ViewModel() {

    private val container = app.container
    private val dao = container.database.messageDao()

    val messages: StateFlow<List<MessageEntity>> = dao.observeAll()
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    val settings: StateFlow<JarvisSettings> = container.settingsStore.settings
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), JarvisSettings())

    val voiceState = container.voice.state
    val partial = container.voice.partial
    val amplitude = container.voice.amplitude
    val speechState = container.speech.state

    private val _ui = MutableStateFlow(ChatUiState())
    val ui: StateFlow<ChatUiState> = _ui.asStateFlow()

    private var confirmation: CompletableDeferred<Boolean>? = null

    init {
        viewModelScope.launch {
            container.voice.finalResults.collect { text ->
                _ui.update { it.copy(listening = false) }
                if (text.isNotBlank()) {
                    send(text, speakReply = settings.value.ttsEnabled)
                }
            }
        }
        viewModelScope.launch {
            container.voice.state.collect { state ->
                when (state) {
                    is ai.jarvis.mobile.core.voice.VoiceState.Listening ->
                        _ui.update { it.copy(listening = true, error = null) }
                    is ai.jarvis.mobile.core.voice.VoiceState.Processing ->
                        _ui.update { it.copy(listening = false) }
                    is ai.jarvis.mobile.core.voice.VoiceState.Error ->
                        _ui.update { it.copy(listening = false, error = state.message) }
                    ai.jarvis.mobile.core.voice.VoiceState.Idle ->
                        _ui.update { it.copy(listening = false) }
                }
            }
        }
    }

    fun setLanguage(language: String) {
        _ui.update { it.copy(listenLanguage = language) }
    }

    fun toggleListening() {
        if (_ui.value.listening) {
            container.voice.stopListening()
            return
        }
        if (_ui.value.busy) {
            _ui.update { it.copy(error = "Wait for the current response to finish before speaking again.") }
            return
        }
        container.speech.stop()
        val language = _ui.value.listenLanguage
        container.voice.start(language)
    }

    fun reportError(message: String) {
        _ui.update { it.copy(error = message) }
    }

    fun setTtsEnabled(enabled: Boolean) {
        viewModelScope.launch {
            container.settingsStore.save(settings.value.copy(ttsEnabled = enabled))
            if (!enabled) container.speech.stop()
        }
    }

    fun send(text: String, speakReply: Boolean = true) {
        val cleaned = text.trim()
        if (cleaned.isEmpty() || _ui.value.busy) return
        container.voice.cancel()
        _ui.update {
            it.copy(
                busy = true,
                error = null,
                streamingText = "",
                status = "Transmitting",
                listening = false,
            )
        }
        viewModelScope.launch {
            try {
                dao.insert(MessageEntity(role = "user", content = cleaned))
                val callIntent = CallIntentParser.parse(cleaned)
                if (callIntent != null && callIntent.hasTarget) {
                    routeCall(callIntent, speakReply)
                    return@launch
                }
                val history = dao.recent(24).reversed()
                val result = container.agent.run(
                    history = history,
                    userText = cleaned,
                    onToken = { token ->
                        _ui.update { it.copy(streamingText = it.streamingText + token) }
                    },
                    onReset = {
                        _ui.update { it.copy(streamingText = "") }
                    },
                    onStatus = { status ->
                        _ui.update { it.copy(status = status) }
                    },
                    confirm = { outcome -> requestConfirmation(outcome) },
                )
                val reply = result.text.trim()
                if (reply.isNotEmpty()) {
                    dao.insert(MessageEntity(role = "assistant", content = reply))
                }
                _ui.update { it.copy(busy = false, status = null, streamingText = "") }
                if (speakReply && settings.value.ttsEnabled && reply.isNotEmpty()) {
                    container.speech.speak(reply)
                }
            } catch (error: Exception) {
                if (error is kotlinx.coroutines.CancellationException) throw error
                val message = when (error) {
                    is ApiException -> when (error.code) {
                        429 -> "The free AI model daily limit was reached. Please try again in a little while."
                        402 -> "The AI service ran out of free credits right now. Please try again later."
                        else -> error.message ?: "Backend error"
                    }
                    else -> error.message ?: "Unexpected failure"
                }
                _ui.update {
                    it.copy(
                        busy = false,
                        status = null,
                        streamingText = "",
                        error = message,
                    )
                }
            } finally {
                confirmation?.cancel()
                confirmation = null
                _ui.update { it.copy(pending = null) }
            }
        }
    }

    /**
     * Chat must never fall through to the generic LLM for a real call command.
     * A unique app contact goes straight to the Calls screen; a missing purpose
     * is asked there by voice before the room starts.
     */
    private suspend fun routeCall(intent: ai.jarvis.mobile.core.call.CallIntent, speakReply: Boolean) {
        _ui.update { it.copy(status = "Preparing call", streamingText = "") }

        if (intent.phone.isNotBlank()) {
            // A carrier number can only open the dialer: JARVIS has no voice
            // path into a normal phone call, so do that directly from Chat.
            val opened = container.device.openDialer(intent.phone)
            val reply = if (opened.success) {
                "Opening the dialer for ${intent.phone}. JARVIS can speak only on an app-to-app call."
            } else {
                opened.message
            }
            finishCallReply(reply, speakReply, reply)
            return
        }

        val contactsResult = runCatching { container.api.callContacts() }
        val contacts = contactsResult.getOrDefault(emptyList())
        val matches = CallIntentParser.bestMatches(intent.contactQuery, contacts) { it.name }
        when {
            matches.size == 1 -> routeToContact(matches.first(), intent, speakReply)
            matches.size > 1 -> {
                container.requestCall(
                    CallDraft(
                        candidates = matches.take(6),
                        contactQuery = intent.contactQuery,
                        purpose = intent.purpose,
                        source = "chat",
                    )
                )
                finishCallReply(
                    "I found ${matches.size} contacts matching \"${intent.contactQuery}\". Choose one in Calls.",
                    speakReply,
                    "I found a few matches. Choose one in the Calls screen.",
                )
            }
            else -> routeToDeviceContact(intent, contactsResult.isFailure, speakReply)
        }
    }

    private suspend fun routeToContact(
        contact: CallContact,
        intent: ai.jarvis.mobile.core.call.CallIntent,
        speakReply: Boolean,
    ) {
        container.requestCall(
            CallDraft(
                contact = contact,
                contactQuery = intent.contactQuery,
                purpose = intent.purpose,
                source = "chat",
            )
        )
        val detail = if (intent.purpose.isBlank()) {
            "Calling ${contact.name}. Tell me the purpose in the call screen."
        } else {
            "Calling ${contact.name} about ${intent.purpose}."
        }
        // The call screen owns the spoken prompt and the live voice session.
        finishCallReply(detail, speakReply, null)
    }

    private suspend fun routeToDeviceContact(
        intent: ai.jarvis.mobile.core.call.CallIntent,
        contactsFailed: Boolean,
        speakReply: Boolean,
    ) {
        val result = runCatching { container.device.searchContacts(intent.contactQuery) }.getOrNull()
        val deviceContacts = if (result?.success == true) parseDeviceContacts(result.message) else emptyList()
        when {
            deviceContacts.size == 1 -> {
                val (name, phone) = deviceContacts.first()
                container.requestCall(
                    CallDraft(
                        displayName = name,
                        contactQuery = intent.contactQuery,
                        phone = phone,
                        purpose = intent.purpose,
                        source = "chat",
                    )
                )
                finishCallReply(
                    "I found $name in your phone contacts. JARVIS cannot speak on a normal carrier call, so I will open the dialer.",
                    speakReply,
                    "I found $name in your phone contacts. I can only speak on an app-to-app call, so I will open the dialer.",
                )
            }
            deviceContacts.size > 1 -> {
                val names = deviceContacts.take(4).joinToString(", ") { it.first }
                finishCallReply(
                    "I found several phone contacts for \"${intent.contactQuery}\": $names. Be more specific, or add one as a JARVIS app contact.",
                    speakReply,
                    "I found several phone contacts. Please be more specific.",
                )
            }
            else -> {
                val prefix = if (contactsFailed) {
                    "I could not load JARVIS contacts from the backend. "
                } else {
                    ""
                }
                finishCallReply(
                    "${prefix}I could not find \"${intent.contactQuery}\" in your JARVIS contacts or phone contacts. Add them in Calls, or give me a mobile number.",
                    speakReply,
                    "${prefix}I could not find that contact. Add them in Calls, or give me a mobile number.",
                )
            }
        }
    }

    private suspend fun finishCallReply(reply: String, speakReply: Boolean, spoken: String?) {
        if (reply.isNotBlank()) {
            dao.insert(MessageEntity(role = "assistant", content = reply))
        }
        _ui.update { it.copy(busy = false, status = null, streamingText = "") }
        if (speakReply && spoken != null && settings.value.ttsEnabled) {
            container.speech.speak(spoken)
        }
    }

    private fun parseDeviceContacts(text: String): List<Pair<String, String>> = text
        .lineSequence()
        .mapNotNull { line ->
            val index = line.lastIndexOf(':')
            if (index <= 0) return@mapNotNull null
            val name = line.substring(0, index).trim()
            val phone = line.substring(index + 1).trim()
            if (name.isBlank() || phone.isBlank()) null else name to phone
        }
        .distinctBy { it.second }
        .toList()

    private suspend fun requestConfirmation(outcome: ToolOutcome): Boolean {
        val deferred = CompletableDeferred<Boolean>()
        confirmation = deferred
        _ui.update { it.copy(pending = PendingAction(outcome.tool, outcome.confirmationLabel)) }
        return try {
            deferred.await()
        } finally {
            confirmation = null
            _ui.update { it.copy(pending = null) }
        }
    }

    fun resolveConfirmation(approved: Boolean) {
        confirmation?.complete(approved)
    }

    fun stopSpeaking() {
        container.speech.stop()
    }

    fun dismissError() {
        _ui.update { it.copy(error = null) }
    }

    fun clearConversation() {
        viewModelScope.launch {
            dao.clear()
            _ui.update { it.copy(error = null, streamingText = "", status = null) }
        }
    }

    override fun onCleared() {
        container.voice.cancel()
        container.speech.stop()
        confirmation?.cancel()
        super.onCleared()
    }
}
