package ai.jarvis.mobile.core.network

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class ToolFunction(val name: String, val arguments: String = "{}")

@Serializable
data class ToolCall(
    val id: String = "",
    val type: String = "function",
    val function: ToolFunction = ToolFunction(""),
)

@Serializable
data class ApiMessage(
    val role: String,
    val content: String? = null,
    @SerialName("tool_calls") val toolCalls: List<ToolCall>? = null,
    @SerialName("tool_call_id") val toolCallId: String? = null,
    val name: String? = null,
)

@Serializable
data class ChatRequest(
    val messages: List<ApiMessage>,
    val thinking: Boolean = false,
    val voice: Boolean = true,
    val model: String? = null,
    @SerialName("max_tokens") val maxTokens: Int = 2048,
    val tools: List<JsonElement> = emptyList(),
    val context: String = "",
)

@Serializable
data class ChatEvent(
    val type: String,
    val text: String? = null,
    val message: String? = null,
    @SerialName("status") val status: Int? = null,
    @SerialName("tool_call") val toolCall: ToolCall? = null,
)

@Serializable
data class ModelInfo(
    val id: String = "",
    val name: String = "",
    val rank: Int = 0,
    val free: Boolean = true,
    val provider: String = "",
    @SerialName("intelligence_index") val intelligenceIndex: Double? = null,
    val tools: Boolean = false,
    val reasoning: Boolean = false,
    val vision: Boolean = false,
    val audio: Boolean = false,
    val video: Boolean = false,
    @SerialName("text_output") val textOutput: Boolean = true,
    @SerialName("context_length") val contextLength: Long = 0,
    @SerialName("max_completion_tokens") val maxCompletionTokens: Long = 0,
    @SerialName("prompt_usd_per_million") val promptUsdPerMillion: Double = 0.0,
    @SerialName("completion_usd_per_million") val completionUsdPerMillion: Double = 0.0,
    @SerialName("rank_reason") val rankReason: String = "",
)

@Serializable
data class ModelCatalogResponse(
    val provider: String = "",
    val default: String = "",
    val models: List<String> = emptyList(),
    val details: List<ModelInfo> = emptyList(),
    val count: Int = 0,
    @SerialName("free_count") val freeCount: Int = 0,
    @SerialName("paid_count") val paidCount: Int = 0,
    val source: String = "",
    val ranking: String = "",
    val note: String = "",
)

@Serializable
data class CallHealth(
    val available: Boolean = false,
    val scope: List<String> = emptyList(),
    val limitations: List<String> = emptyList(),
    val supabase: Boolean = false,
    val agent: String = "",
    val hud: String = "",
)

@Serializable
data class HealthInfo(
    val status: String = "unknown",
    val version: String = "",
    val provider: String = "",
    val model: String = "",
    val models: List<String> = emptyList(),
    @SerialName("model_details") val modelDetails: List<ModelInfo> = emptyList(),
    val vision: Boolean = false,
    val tts: String = "",
    val telugu_tts: Boolean = false,
    val configured: Boolean = false,
    val calls: CallHealth? = null,
    @SerialName("free_models") val freeModels: Int = 0,
    @SerialName("paid_models") val paidModels: Int = 0,
)

@Serializable
data class SpeechRequest(
    val text: String,
    val language: String? = null,
    val voice: String? = null,
    val gender: String = "male",
    val rate: String? = null,
    val pitch: String? = null,
)

@Serializable
data class SpeechClip(
    val text: String = "",
    val voice: String = "",
    @SerialName("audio_b64") val audioB64: String = "",
    @SerialName("pause_after_ms") val pauseAfterMs: Int = 300,
    @SerialName("breath_after") val breathAfter: Boolean = false,
)

@Serializable
data class SpeechBundle(
    val language: String = "en-IN",
    val normalized: String = "",
    val clips: List<SpeechClip> = emptyList(),
)

@Serializable
data class VisionObject(val label: String = "", val details: String = "")

@Serializable
data class VisionAnalysis(
    val description: String = "",
    val objects: List<VisionObject> = emptyList(),
    val text: String = "",
    val translation: String = "",
    val answer: String = "",
    val safety: String = "",
)

@Serializable
data class VisionResponse(
    val mode: String = "",
    val result: VisionAnalysis = VisionAnalysis(),
    val provider: String = "",
    val model: String = "",
)

@Serializable
data class CallCapabilities(
    val livekit: Boolean = false,
    val supabase: Boolean = false,
    @SerialName("agent_name") val agentName: String = "",
    @SerialName("app_calls") val appCalls: Boolean = false,
    @SerialName("inbound_screening") val inboundScreening: Boolean = false,
    @SerialName("screening_enabled") val screeningEnabled: Boolean = false,
    val scope: List<String> = emptyList(),
    val limitations: List<String> = emptyList(),
    val models: List<String> = emptyList(),
)

@Serializable
data class CallRules(
    @SerialName("screening_enabled") val screeningEnabled: Boolean = false,
    val language: String = "auto",
    val greeting: String = "",
    @SerialName("voice_greeting_te") val voiceGreetingTe: String = "",
    @SerialName("unknown_policy") val unknownPolicy: String = "screen_and_take_message",
    @SerialName("approved_action") val approvedAction: String = "announce_and_connect_app",
    @SerialName("max_duration_seconds") val maxDurationSeconds: Int = 600,
    val storage: String = "",
)

@Serializable
data class CallRulesRequest(
    @SerialName("screening_enabled") val screeningEnabled: Boolean? = null,
    val language: String? = null,
    val greeting: String? = null,
    @SerialName("voice_greeting_te") val voiceGreetingTe: String? = null,
    @SerialName("unknown_policy") val unknownPolicy: String? = null,
    @SerialName("approved_action") val approvedAction: String? = null,
    @SerialName("max_duration_seconds") val maxDurationSeconds: Int? = null,
)

@Serializable
data class CallContact(
    val id: String = "",
    val name: String = "",
    val phone: String = "",
    val relation: String = "",
    val approved: Boolean = true,
    val notes: String = "",
)

@Serializable
data class CallStartRequest(
    val mode: String = "app",
    @SerialName("contact_id") val contactId: String? = null,
    val label: String = "",
    val subject: String = "",
    val language: String = "auto",
    val record: Boolean = false,
    val invite: Boolean = false,
)

@Serializable
data class CallInvite(
    val url: String = "",
    val token: String = "",
    val identity: String = "",
    @SerialName("call_id") val callId: String = "",
    @SerialName("room_name") val roomName: String = "",
    @SerialName("livekit_url") val livekitUrl: String = "",
    @SerialName("contact_name") val contactName: String = "",
    val subject: String = "",
    val record: Boolean = false,
    @SerialName("expires_in") val expiresIn: Int = 0,
    val note: String = "",
)

@Serializable
data class CallStartResponse(
    @SerialName("call_id") val callId: String = "",
    @SerialName("room_name") val roomName: String = "",
    @SerialName("livekit_url") val livekitUrl: String = "",
    val token: String = "",
    val identity: String = "",
    @SerialName("agent_name") val agentName: String = "",
    val status: String = "",
    val record: Boolean = false,
    val invite: CallInvite? = null,
)

@Serializable
data class CallRecordingSummary(
    val enabled: Boolean = false,
    val consent: String = "",
)

@Serializable
data class CallSummary(
    @SerialName("call_id") val callId: String = "",
    @SerialName("contact_name") val contactName: String = "",
    val purpose: String = "",
    val status: String = "",
    @SerialName("duration_seconds") val durationSeconds: Int = 0,
    val recording: CallRecordingSummary = CallRecordingSummary(),
    val explanation: String = "",
    val note: String = "",
)

@Serializable
data class CallEvent(
    val id: String = "",
    @SerialName("call_id") val callId: String = "",
    val type: String = "",
    val role: String = "",
    val text: String = "",
    @SerialName("created_at") val createdAt: Long = 0,
    val data: JsonElement? = null,
)

@Serializable
data class CallLog(
    val id: String = "",
    @SerialName("room_name") val roomName: String = "",
    val mode: String = "",
    val status: String = "",
    val direction: String = "",
    @SerialName("contact_name") val contactName: String = "",
    val subject: String = "",
    @SerialName("started_at") val startedAt: Long = 0,
    @SerialName("ended_at") val endedAt: Long? = null,
    @SerialName("duration_seconds") val durationSeconds: Int = 0,
)

@Serializable
data class ApiError(val detail: String = "")

@Serializable
data class EndCallRequest(val reason: String = "ended by user")

@Serializable
data class CallContactsResponse(val contacts: List<CallContact> = emptyList())

@Serializable
data class CallContactResponse(val contact: CallContact = CallContact())

@Serializable
data class CallHistoryResponse(val calls: List<CallLog> = emptyList())

@Serializable
data class CallEventRequest(
    @SerialName("call_id") val callId: String,
    val type: String,
    val role: String = "",
    val text: String = "",
)

class ApiException(message: String, val code: Int = 0) : Exception(message)
