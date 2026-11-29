package ai.jarvis.mobile.core

import android.content.Context
import ai.jarvis.mobile.core.agent.AgentOrchestrator
import ai.jarvis.mobile.core.call.CallManager
import ai.jarvis.mobile.core.data.JarvisDatabase
import ai.jarvis.mobile.core.data.SettingsStore
import ai.jarvis.mobile.core.network.CallInvite
import ai.jarvis.mobile.core.network.JarvisApi
import ai.jarvis.mobile.core.system.DeviceController
import ai.jarvis.mobile.core.system.ToolRegistry
import ai.jarvis.mobile.core.voice.SpeechController
import ai.jarvis.mobile.core.voice.VoiceRecognizer
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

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

    fun acceptInvite(invite: CallInvite) {
        _pendingInvite.value = invite
        _openCalls.value = true
    }

    fun consumePendingInvite(): CallInvite? {
        val invite = _pendingInvite.value
        _pendingInvite.value = null
        _openCalls.value = false
        return invite
    }
}
