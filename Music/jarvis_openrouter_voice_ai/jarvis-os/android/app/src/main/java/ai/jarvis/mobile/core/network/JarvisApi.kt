package ai.jarvis.mobile.core.network

import ai.jarvis.mobile.core.data.SettingsStore
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

class JarvisApi(
    private val settingsStore: SettingsStore,
    private val client: OkHttpClient = defaultClient(),
) {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        encodeDefaults = true
        isLenient = true
    }

    private suspend fun baseUrl(): String {
        val value = settingsStore.snapshot().backendUrl.trim().trimEnd('/')
        if (value.isBlank()) throw ApiException("Backend URL is not set. Open Settings and enter your server address.")
        return value
    }

    private suspend fun authHeader(): String {
        val token = settingsStore.snapshot().deviceToken.trim()
        if (token.isBlank()) throw ApiException("Device token is not set. Open Settings and enter the pairing token.")
        return "Bearer $token"
    }

    suspend fun health(): HealthInfo = withContext(Dispatchers.IO) {
        val url = "${baseUrl()}/v1/health"
        val request = Request.Builder().url(url).get().build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) {
                    throw ApiException("Health check failed (HTTP ${response.code})", response.code)
                }
                json.decodeFromString(HealthInfo.serializer(), body)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Cannot reach the backend at ${baseUrl()}. Check Wi-Fi, the URL, and that the server is running.")
        } catch (error: Exception) {
            throw ApiException("Backend returned an unreadable health response: ${error.message}")
        }
    }

    suspend fun models(): ModelCatalogResponse = withContext(Dispatchers.IO) {
        val request = Request.Builder().url("${baseUrl()}/v1/models").get().build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) {
                    throw ApiException("Model catalogue failed (HTTP ${response.code})", response.code)
                }
                json.decodeFromString(ModelCatalogResponse.serializer(), body)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Model catalogue unreachable: ${error.message}")
        } catch (error: Exception) {
            throw ApiException("Model catalogue was unreadable: ${error.message}")
        }
    }

    fun streamChat(
        messages: List<ApiMessage>,
        thinking: Boolean,
        voice: Boolean,
        tools: List<JsonElement>,
        context: String,
        model: String? = null,
    ): Flow<ChatEvent> = callbackFlow {
        val base = runCatching { baseUrl() }.getOrElse {
            trySend(ChatEvent(type = "error", message = it.message ?: "Backend URL is not set"))
            close()
            return@callbackFlow
        }
        val auth = runCatching { authHeader() }.getOrElse {
            trySend(ChatEvent(type = "error", message = it.message ?: "Device token is not set"))
            close()
            return@callbackFlow
        }
        val payload = ChatRequest(
            messages = messages,
            thinking = thinking,
            voice = voice,
            model = model?.trim()?.ifBlank { null },
            tools = tools,
            context = context,
        )
        val body = json.encodeToString(ChatRequest.serializer(), payload)
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder()
            .url("$base/v1/chat/stream")
            .header("Authorization", auth)
            .header("Accept", "text/event-stream")
            .post(body)
            .build()
        val call = client.newCall(request)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, error: IOException) {
                trySend(ChatEvent(type = "error", message = "Connection lost: ${error.message ?: "network error"}"))
                close()
            }

            override fun onResponse(call: Call, response: Response) {
                response.use { res ->
                    if (!res.isSuccessful) {
                        val text = runCatching { res.body.string() }.getOrDefault("")
                        trySend(
                            ChatEvent(
                                type = "error",
                                message = "Backend error ${res.code}: ${text.take(300).ifBlank { "no details" }}",
                            )
                        )
                        close()
                        return
                    }
                    val source = res.body.source()
                    try {
                        while (!source.exhausted()) {
                            val line = source.readUtf8Line() ?: break
                            if (!line.startsWith("data:")) continue
                            val data = line.removePrefix("data:").trim()
                            if (data.isEmpty()) continue
                            val event = runCatching {
                                json.decodeFromString(ChatEvent.serializer(), data)
                            }.getOrNull() ?: continue
                            if (event.type == "error") {
                                trySend(event)
                                close()
                                return
                            }
                            trySend(event)
                        }
                        close()
                    } catch (error: IOException) {
                        trySend(ChatEvent(type = "error", message = "Stream interrupted: ${error.message}"))
                        close()
                    }
                }
            }
        })
        awaitClose { call.cancel() }
    }

    suspend fun speechSegments(
        text: String,
        language: String?,
        gender: String,
    ): SpeechBundle = withContext(Dispatchers.IO) {
        val payload = SpeechRequest(text = text.take(1600), language = language, gender = gender)
        val body = json.encodeToString(SpeechRequest.serializer(), payload)
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder()
            .url("${baseUrl()}/v1/tts/segments")
            .header("Authorization", authHeader())
            .post(body)
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val raw = response.body.string()
                if (!response.isSuccessful) {
                    throw ApiException("Speech failed (HTTP ${response.code}): ${raw.take(300)}", response.code)
                }
                json.decodeFromString(SpeechBundle.serializer(), raw)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Speech backend unreachable: ${error.message}")
        }
    }

    suspend fun analyzeImage(
        bytes: ByteArray,
        mime: String,
        mode: String,
        question: String,
    ): VisionResponse = withContext(Dispatchers.IO) {
        val imageBody = bytes.toRequestBody(mime.toMediaType())
        val multipart = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("image", "capture.jpg", imageBody)
            .addFormDataPart("mode", mode)
            .addFormDataPart("question", question)
            .build()
        val request = Request.Builder()
            .url("${baseUrl()}/v1/vision/analyze")
            .header("Authorization", authHeader())
            .post(multipart)
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val raw = response.body.string()
                if (!response.isSuccessful) {
                    throw ApiException("Vision failed (HTTP ${response.code}): ${raw.take(300)}", response.code)
                }
                json.decodeFromString(VisionResponse.serializer(), raw)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Vision backend unreachable: ${error.message}")
        }
    }

    suspend fun callCapabilities(): CallCapabilities = withContext(Dispatchers.IO) {
        val request = Request.Builder().url("${baseUrl()}/v1/calls/capabilities").get().build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) throw ApiException("Call capability check failed (HTTP ${response.code})", response.code)
                json.decodeFromString(CallCapabilities.serializer(), body)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Cannot reach the call backend: ${error.message}")
        }
    }

    suspend fun callRules(): CallRules = withContext(Dispatchers.IO) {
        val request = Request.Builder().url("${baseUrl()}/v1/calls/rules").header("Authorization", authHeader()).get().build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) throw ApiException("Call rules failed (HTTP ${response.code}): ${body.take(200)}", response.code)
                json.decodeFromString(CallRules.serializer(), body)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Call rules unreachable: ${error.message}")
        }
    }

    suspend fun saveCallRules(request: CallRulesRequest): CallRules = withContext(Dispatchers.IO) {
        val body = json.encodeToString(CallRulesRequest.serializer(), request)
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val httpRequest = Request.Builder()
            .url("${baseUrl()}/v1/calls/rules")
            .header("Authorization", authHeader())
            .put(body)
            .build()
        try {
            client.newCall(httpRequest).execute().use { response ->
                val raw = response.body.string()
                if (!response.isSuccessful) throw ApiException("Saving call rules failed (HTTP ${response.code}): ${raw.take(200)}", response.code)
                json.decodeFromString(CallRules.serializer(), raw)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Saving call rules failed: ${error.message}")
        }
    }

    suspend fun callContacts(): List<CallContact> = withContext(Dispatchers.IO) {
        val request = Request.Builder().url("${baseUrl()}/v1/calls/contacts").header("Authorization", authHeader()).get().build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) throw ApiException("Contacts failed (HTTP ${response.code})", response.code)
                json.decodeFromString(CallContactsResponse.serializer(), body).contacts
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Contacts unreachable: ${error.message}")
        }
    }

    suspend fun saveCallContact(contact: CallContact): CallContact = withContext(Dispatchers.IO) {
        val body = json.encodeToString(CallContact.serializer(), contact)
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder()
            .url("${baseUrl()}/v1/calls/contacts")
            .header("Authorization", authHeader())
            .post(body)
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val raw = response.body.string()
                if (!response.isSuccessful) throw ApiException("Saving contact failed (HTTP ${response.code}): ${raw.take(200)}", response.code)
                json.decodeFromString(CallContactResponse.serializer(), raw).contact
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Saving contact failed: ${error.message}")
        }
    }

    suspend fun startCall(request: CallStartRequest): CallStartResponse = withContext(Dispatchers.IO) {
        val body = json.encodeToString(CallStartRequest.serializer(), request)
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val httpRequest = Request.Builder()
            .url("${baseUrl()}/v1/calls/start")
            .header("Authorization", authHeader())
            .post(body)
            .build()
        try {
            client.newCall(httpRequest).execute().use { response ->
                val raw = response.body.string()
                if (!response.isSuccessful) {
                    val detail = runCatching { json.decodeFromString(ApiError.serializer(), raw).detail }
                        .getOrDefault(raw.take(300))
                    throw ApiException(detail, response.code)
                }
                json.decodeFromString(CallStartResponse.serializer(), raw)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Starting the call failed: ${error.message}")
        }
    }

    suspend fun endCall(callId: String, reason: String = "ended by user") = withContext(Dispatchers.IO) {
        val body = json.encodeToString(EndCallRequest.serializer(), EndCallRequest(reason))
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder()
            .url("${baseUrl()}/v1/calls/${URLEncoder.encode(callId, "UTF-8")}/end")
            .header("Authorization", authHeader())
            .post(body)
            .build()
        try {
            client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) throw ApiException("Ending call failed (HTTP ${response.code})", response.code)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Ending call failed: ${error.message}")
        }
    }

    suspend fun callHistory(limit: Int = 25): List<CallLog> = withContext(Dispatchers.IO) {
        val request = Request.Builder()
            .url("${baseUrl()}/v1/calls?limit=$limit")
            .header("Authorization", authHeader())
            .get()
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) throw ApiException("Call history failed (HTTP ${response.code})", response.code)
                json.decodeFromString(CallHistoryResponse.serializer(), body).calls
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Call history unreachable: ${error.message}")
        }
    }

    suspend fun callSummary(callId: String): CallSummary = withContext(Dispatchers.IO) {
        val request = Request.Builder()
            .url("${baseUrl()}/v1/calls/${URLEncoder.encode(callId, "UTF-8")}/summary")
            .header("Authorization", authHeader())
            .get()
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val body = response.body.string()
                if (!response.isSuccessful) {
                    val detail = runCatching { json.decodeFromString(ApiError.serializer(), body).detail }
                        .getOrDefault(body.take(300))
                    throw ApiException(detail, response.code)
                }
                json.decodeFromString(CallSummary.serializer(), body)
            }
        } catch (error: ApiException) {
            throw error
        } catch (error: IOException) {
            throw ApiException("Call summary unreachable: ${error.message}")
        }
    }

    fun callEventStream(token: String): Flow<CallEvent> = callbackFlow {
        val base = baseUrl()
        val socketBase = when {
            base.startsWith("https://") -> "wss://" + base.removePrefix("https://")
            base.startsWith("http://") -> "ws://" + base.removePrefix("http://")
            else -> base
        }
        val url = "$socketBase/ws/calls?token=${URLEncoder.encode(token, "UTF-8")}"
        val socket = client.newWebSocket(Request.Builder().url(url).build(), object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                val event = runCatching { json.decodeFromString(CallEvent.serializer(), text) }.getOrNull() ?: return
                trySend(event)
            }

            override fun onFailure(webSocket: WebSocket, error: Throwable, response: Response?) {
                trySend(CallEvent(type = "error", text = "Call event stream failed: ${error.message ?: "network error"}"))
                close()
            }
        })
        awaitClose { socket.close(1000, "closed") }
    }

    companion object {
        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(150, TimeUnit.SECONDS)
            .writeTimeout(45, TimeUnit.SECONDS)
            .callTimeout(180, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build()
    }
}
