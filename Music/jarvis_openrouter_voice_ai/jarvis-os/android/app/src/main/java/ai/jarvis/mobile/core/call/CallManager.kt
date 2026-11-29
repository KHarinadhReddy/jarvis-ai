package ai.jarvis.mobile.core.call

import android.app.Application
import android.content.Context
import android.content.Intent
import ai.jarvis.mobile.core.network.CallStartResponse
import androidx.core.content.ContextCompat
import io.livekit.android.LiveKit
import io.livekit.android.RoomOptions
import io.livekit.android.events.RoomEvent
import io.livekit.android.events.collect
import io.livekit.android.room.Room
import io.livekit.android.util.flow
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

sealed interface CallConnectionState {
    data object Idle : CallConnectionState
    data class Connecting(val callId: String) : CallConnectionState
    data class Connected(val callId: String, val roomName: String) : CallConnectionState
    data class Failed(val message: String) : CallConnectionState
}

class CallManager(context: Context) {
    private val application = context.applicationContext as Application
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    val room: Room = LiveKit.create(
        appContext = application,
        options = RoomOptions(adaptiveStream = false, dynacast = false),
    )

    private val _state = MutableStateFlow<CallConnectionState>(CallConnectionState.Idle)
    val state: StateFlow<CallConnectionState> = _state.asStateFlow()

    private val _micEnabled = MutableStateFlow(false)
    val micEnabled: StateFlow<Boolean> = _micEnabled.asStateFlow()

    private val _remoteCount = MutableStateFlow(0)
    val remoteCount: StateFlow<Int> = _remoteCount.asStateFlow()

    private var activeCallId: String = ""

    init {
        scope.launch {
            room::remoteParticipants.flow.map { it.size }.collect { _remoteCount.value = it }
        }
        scope.launch {
            room.events.collect { event ->
                when (event) {
                    is RoomEvent.Connected -> {
                        if (activeCallId.isNotBlank()) {
                            _state.value = CallConnectionState.Connected(
                                activeCallId,
                                room.name ?: "",
                            )
                        }
                        startForeground()
                    }

                    is RoomEvent.Disconnected -> {
                        _micEnabled.value = false
                        _state.value = CallConnectionState.Idle
                        stopForeground()
                    }

                    is RoomEvent.FailedToConnect -> {
                        _state.value = CallConnectionState.Failed(
                            event.error.message ?: "LiveKit connection failed",
                        )
                        stopForeground()
                    }

                    is RoomEvent.ParticipantConnected -> {
                        _remoteCount.value = room.remoteParticipants.size
                    }

                    is RoomEvent.ParticipantDisconnected -> {
                        _remoteCount.value = room.remoteParticipants.size
                    }

                    else -> Unit
                }
            }
        }
    }

    suspend fun connect(info: CallStartResponse) = withContext(Dispatchers.IO) {
        activeCallId = info.callId
        _state.value = CallConnectionState.Connecting(info.callId)
        try {
            room.connect(info.livekitUrl, info.token)
            room.localParticipant.setMicrophoneEnabled(true)
            _micEnabled.value = true
        } catch (error: Exception) {
            activeCallId = ""
            _state.value = CallConnectionState.Failed(error.message ?: "Unable to join call")
            stopForeground()
            throw error
        }
    }

    suspend fun setMicEnabled(enabled: Boolean) = withContext(Dispatchers.IO) {
        room.localParticipant.setMicrophoneEnabled(enabled)
        _micEnabled.value = enabled
    }

    fun disconnect() {
        activeCallId = ""
        room.disconnect()
        _micEnabled.value = false
        _state.value = CallConnectionState.Idle
        stopForeground()
    }

    fun release() {
        room.release()
        stopForeground()
    }

    private fun startForeground() {
        runCatching {
            val intent = Intent(application, CallForegroundService::class.java)
            ContextCompat.startForegroundService(application, intent)
        }
    }

    private fun stopForeground() {
        runCatching { application.stopService(Intent(application, CallForegroundService::class.java)) }
    }
}
