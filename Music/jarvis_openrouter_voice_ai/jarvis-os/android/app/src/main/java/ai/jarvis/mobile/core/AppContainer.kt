package ai.jarvis.mobile.core

import android.content.Context
import ai.jarvis.mobile.core.agent.AgentOrchestrator
import ai.jarvis.mobile.core.call.CallManager
import ai.jarvis.mobile.core.data.JarvisDatabase
import ai.jarvis.mobile.core.data.SettingsStore
import ai.jarvis.mobile.core.network.CallContact
import ai.jarvis.mobile.core.network.CallInvite
import ai.jarvis.mobile.core.network.JarvisApi
import ai.jarvis.mobile.core.system.DeviceController
import ai.jarvis.mobile.core.system.ToolRegistry
import ai.jarvis.mobile.core.voice.SpeechController
import ai.jarvis.mobile.core.voice.VoiceRecognizer
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * A call request that crossed screens. Chat or a global voice command fills
 * this in, then the Calls tab consumes it and either starts the call or asks
 * for the missing purpose.
 */
data class CallDraft(
    val contact: CallContact? = null,
    val candidates: List<CallContact> = emptyList(),
    val contactQuery: String = "",
    val displayName: String = "",
    val phone: String = "",
    val purpose: String = "",
    val record: Boolean = false,
    val source: String = "app",
)

class AppContainer(context: Context) {
    val settingsStore = SettingsStore(context)
    val database = JarvisDatabase.create(context)
    val api = JarvisApi(settingsStore)
    val device = DeviceController(context)
    val tools = ToolRegistry(device)
    val agent = AgentOrchestrator(api, tools, settingsStore, database)
    val speech = SpeechController(context, api, settingsStore)
    val voice = VoiceRecognizer(context)
    val callVoice = VoiceRecognizer(context)
    val callManager = CallManager(context)

    private val _pendingInvite = MutableStateFlow<CallInvite?>(null)
    val pendingInvite: StateFlow<CallInvite?> = _pendingInvite.asStateFlow()

    private val _openCalls = MutableStateFlow(false)
    val openCalls: StateFlow<Boolean> = _openCalls.asStateFlow()

    private val _pendingCall = MutableStateFlow<CallDraft?>(null)
    val pendingCall: StateFlow<CallDraft?> = _pendingCall.asStateFlow()

    fun acceptInvite(invite: CallInvite) {
        _pendingInvite.value = invite
        _openCalls.value = true
    }

    fun requestCall(draft: CallDraft) {
        _pendingCall.value = draft
        _openCalls.value = true
    }

    fun consumePendingInvite(): CallInvite? {
        val invite = _pendingInvite.value
        _pendingInvite.value = null
        return invite
    }

    fun consumePendingCall(): CallDraft? {
        val draft = _pendingCall.value
        _pendingCall.value = null
        return draft
    }

    /**
     * Navigation owns this flag. Clearing it in the consumer caused a race:
     * an already-alive Calls screen could consume the draft and reset the flag
     * before the root observed it, leaving the user on the Chat screen.
     */
    fun consumeOpenCalls() {
        _openCalls.value = false
    }
}
