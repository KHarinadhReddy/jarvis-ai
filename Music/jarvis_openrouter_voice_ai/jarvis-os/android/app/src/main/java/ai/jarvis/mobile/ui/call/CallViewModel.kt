package ai.jarvis.mobile.ui.call

import ai.jarvis.mobile.JarvisApp
import ai.jarvis.mobile.core.call.CallConnectionState
import ai.jarvis.mobile.core.network.CallCapabilities
import ai.jarvis.mobile.core.network.CallContact
import ai.jarvis.mobile.core.network.CallEvent
import ai.jarvis.mobile.core.network.CallLog
import ai.jarvis.mobile.core.network.CallRules
import ai.jarvis.mobile.core.network.CallRulesRequest
import ai.jarvis.mobile.core.network.CallStartRequest
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch

class CallViewModel(private val app: JarvisApp) : ViewModel() {

    private val api = app.container.api
    val callManager = app.container.callManager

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

    init {
        refresh()
        observeEvents()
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
                    if (event.type in setOf("user_speech", "agent_speech", "message", "decision")) {
                        _events.value = (_events.value + event).takeLast(120)
                    }
                    if (event.type == "call_status" || event.type == "call_end") {
                        refresh()
                    }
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

    fun startCall(label: String, subject: String, contactId: String? = null) {
        viewModelScope.launch {
            if (!_capabilities.value.livekit) {
                _notice.value = "LiveKit is not configured on the backend. Add LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET."
                return@launch
            }
            _busy.value = true
            runCatching {
                val info = api.startCall(
                    CallStartRequest(
                        label = label.trim().ifBlank { "J.A.R.V.I.S. user" },
                        subject = subject.trim(),
                        contactId = contactId,
                    )
                )
                _events.value = emptyList()
                callManager.connect(info)
                refresh()
                "Call connected. JARVIS is in the room."
            }.fold(
                onSuccess = { _notice.value = it },
                onFailure = { _notice.value = it.message ?: "Could not start the call" },
            )
            _busy.value = false
        }
    }

    fun endCall() {
        viewModelScope.launch {
            val callId = when (val state = callManager.state.value) {
                is CallConnectionState.Connecting -> state.callId
                is CallConnectionState.Connected -> state.callId
                else -> null
            }
            callManager.disconnect()
            if (!callId.isNullOrBlank()) {
                runCatching { api.endCall(callId) }
                    .onFailure { _notice.value = it.message ?: "Call ended locally; backend update failed" }
            }
            refresh()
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
}
