package ai.jarvis.mobile.ui.call

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import ai.jarvis.mobile.core.call.CallConnectionState
import ai.jarvis.mobile.core.network.CallEvent
import ai.jarvis.mobile.core.voice.VoiceState
import ai.jarvis.mobile.ui.components.EmptyState
import ai.jarvis.mobile.ui.components.HudAction
import ai.jarvis.mobile.ui.components.HudPanel
import ai.jarvis.mobile.ui.components.KeyValueRow
import ai.jarvis.mobile.ui.components.SectionLabel
import ai.jarvis.mobile.ui.components.StatusDot
import ai.jarvis.mobile.ui.theme.Amber
import ai.jarvis.mobile.ui.theme.Cyan
import ai.jarvis.mobile.ui.theme.Danger
import ai.jarvis.mobile.ui.theme.Success
import ai.jarvis.mobile.ui.theme.TextMuted
import ai.jarvis.mobile.ui.theme.TextPrimary
import ai.jarvis.mobile.ui.theme.TextSecondary
import kotlinx.coroutines.delay
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@Composable
fun CallScreen(
    viewModel: CallViewModel,
    bottomPadding: androidx.compose.foundation.layout.PaddingValues,
) {
    val capabilities by viewModel.capabilities.collectAsStateWithLifecycle()
    val rules by viewModel.rules.collectAsStateWithLifecycle()
    val contacts by viewModel.contacts.collectAsStateWithLifecycle()
    val history by viewModel.history.collectAsStateWithLifecycle()
    val events by viewModel.events.collectAsStateWithLifecycle()
    val notice by viewModel.notice.collectAsStateWithLifecycle()
    val busy by viewModel.busy.collectAsStateWithLifecycle()
    val connection by viewModel.callManager.state.collectAsStateWithLifecycle()
    val micEnabled by viewModel.callManager.micEnabled.collectAsStateWithLifecycle()
    val remoteCount by viewModel.callManager.remoteCount.collectAsStateWithLifecycle()
    val voiceState by viewModel.voiceState.collectAsStateWithLifecycle()
    val voicePartial by viewModel.voicePartial.collectAsStateWithLifecycle()
    val voiceStage by viewModel.voiceStage.collectAsStateWithLifecycle()
    val voicePrompt by viewModel.voicePrompt.collectAsStateWithLifecycle()
    val voiceHeard by viewModel.voiceHeard.collectAsStateWithLifecycle()
    val pendingContact by viewModel.pendingContact.collectAsStateWithLifecycle()
    val pendingPurpose by viewModel.pendingPurpose.collectAsStateWithLifecycle()
    val pendingRecord by viewModel.pendingRecord.collectAsStateWithLifecycle()
    val lastInvite by viewModel.lastInvite.collectAsStateWithLifecycle()
    val summary by viewModel.summary.collectAsStateWithLifecycle()

    val context = LocalContext.current
    var label by remember { mutableStateOf("") }
    var subject by remember { mutableStateOf("") }
    var selectedContactId by remember { mutableStateOf<String?>(null) }
    var contactName by remember { mutableStateOf("") }
    var contactPhone by remember { mutableStateOf("") }
    var approved by remember { mutableStateOf(true) }
    var recordChoice by remember { mutableStateOf(false) }
    var inviteChoice by remember { mutableStateOf(true) }
    var typedAnswer by remember { mutableStateOf("") }
    var voicePermissionRequested by remember { mutableStateOf(false) }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) {
            if (voicePermissionRequested) {
                voicePermissionRequested = false
                viewModel.startVoiceCommand()
            } else {
                viewModel.startCall(label, subject, selectedContactId, recordChoice, inviteChoice)
            }
        } else {
            voicePermissionRequested = false
            viewModel.dismissNotice()
        }
    }

    LaunchedEffect(notice) {
        if (notice != null) {
            delay(6_000)
            viewModel.dismissNotice()
        }
    }

    val active = connection is CallConnectionState.Connecting || connection is CallConnectionState.Connected
    val listening = voiceState is VoiceState.Listening || voiceState is VoiceState.Processing
    val statusText = when (connection) {
        CallConnectionState.Idle -> "idle"
        is CallConnectionState.Connecting -> "connecting"
        is CallConnectionState.Connected -> "connected"
        is CallConnectionState.Failed -> "failed"
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(bottom = bottomPadding.calculateBottomPadding() + 16.dp),
    ) {
        Spacer(Modifier.height(10.dp))
        Text("CALL ASSISTANT", style = MaterialTheme.typography.labelLarge, color = Cyan)
        Text(
            "Say “Call <contact>”, confirm, give a purpose, then connect app-to-app.",
            style = MaterialTheme.typography.labelSmall,
            color = TextMuted,
        )

        if (notice != null) {
            Spacer(Modifier.height(10.dp))
            HudPanel(modifier = Modifier.fillMaxWidth(), contentPadding = 12.dp) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    StatusDot(true, if (capabilities.livekit) Cyan else Amber)
                    Spacer(Modifier.width(8.dp))
                    Text(notice ?: "", color = TextPrimary, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                    TextButton(onClick = viewModel::dismissNotice) { Text("OK", color = Cyan) }
                }
            }
        }

        Spacer(Modifier.height(12.dp))
        HudPanel(title = "Live call", modifier = Modifier.fillMaxWidth()) {
            KeyValueRow("Status", statusText, valueColor = if (active) Success else TextSecondary)
            KeyValueRow("Link", if (capabilities.livekit) "LiveKit configured" else "not configured", valueColor = if (capabilities.livekit) Success else Amber)
            KeyValueRow("Agent", capabilities.agentName.ifBlank { "not set" })
            KeyValueRow("Participants", remoteCount.toString())
            KeyValueRow("Storage", rules.storage.ifBlank { "memory" })
            KeyValueRow(
                "Recording",
                when {
                    pendingRecord -> "consented (voice flow)"
                    recordChoice -> "consented"
                    else -> "off"
                },
                valueColor = if (recordChoice || pendingRecord) Amber else TextSecondary,
            )
            Spacer(Modifier.height(10.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                HudAction(
                    label = "Voice call",
                    icon = Icons.Filled.Mic,
                    onClick = {
                        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                            viewModel.startVoiceCommand()
                        } else {
                            voicePermissionRequested = true
                            micPermission.launch(Manifest.permission.RECORD_AUDIO)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !active && !busy && !listening,
                    accent = Cyan,
                )
                HudAction(
                    label = "Start call",
                    icon = Icons.Filled.Call,
                    onClick = {
                        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                            viewModel.startCall(label, subject, selectedContactId, recordChoice, inviteChoice)
                        } else {
                            micPermission.launch(Manifest.permission.RECORD_AUDIO)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !active && !busy,
                    accent = Cyan,
                )
                HudAction(
                    label = "End call",
                    icon = Icons.Filled.CallEnd,
                    onClick = viewModel::endCall,
                    modifier = Modifier.weight(1f),
                    enabled = active,
                    accent = Danger,
                )
                HudAction(
                    label = if (micEnabled) "Mute" else "Unmute",
                    icon = if (micEnabled) Icons.Filled.MicOff else Icons.Filled.Mic,
                    onClick = { viewModel.setMicEnabled(!micEnabled) },
                    modifier = Modifier.weight(1f),
                    enabled = active,
                    accent = Amber,
                )
            }
            Text(
                "The microphone is off until you start a call or tap Voice call. This stack does not dial arbitrary phone numbers.",
                style = MaterialTheme.typography.labelSmall,
                color = TextMuted,
                modifier = Modifier.padding(top = 8.dp),
            )
        }

        Spacer(Modifier.height(12.dp))
        HudPanel(title = "Voice command", modifier = Modifier.fillMaxWidth()) {
            KeyValueRow("Stage", voiceStage.name.lowercase(Locale.getDefault()).replace('_', ' '))
            KeyValueRow("Recognizer", voiceState::class.simpleName ?: "idle")
            pendingContact?.let { KeyValueRow("Contact", it.name, valueColor = Cyan) }
            if (pendingPurpose.isNotBlank()) KeyValueRow("Purpose", pendingPurpose)
            if (voicePrompt.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                Text("JARVIS: $voicePrompt", color = Cyan, style = MaterialTheme.typography.bodyMedium)
            }
            if (voiceHeard.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text("You: $voiceHeard", color = TextPrimary, style = MaterialTheme.typography.bodyMedium)
            }
            if (voicePartial.isNotBlank() && voicePartial != voiceHeard) {
                Spacer(Modifier.height(4.dp))
                Text("Listening: $voicePartial", color = TextMuted, style = MaterialTheme.typography.labelSmall)
            }
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = typedAnswer,
                onValueChange = { typedAnswer = it },
                label = { Text("Type answer if voice fails") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        viewModel.handleVoiceInput(typedAnswer)
                        typedAnswer = ""
                    },
                    enabled = typedAnswer.isNotBlank() && !busy,
                    colors = ButtonDefaults.buttonColors(containerColor = Cyan),
                    modifier = Modifier.weight(1f),
                ) { Text("Send", color = androidx.compose.ui.graphics.Color.Black) }
                TextButton(
                    onClick = {
                        viewModel.cancelVoiceCommand()
                        typedAnswer = ""
                    },
                    modifier = Modifier.weight(1f),
                ) { Text("Cancel", color = Danger) }
            }
        }

        Spacer(Modifier.height(12.dp))
        HudPanel(title = "New app call", modifier = Modifier.fillMaxWidth()) {
            if (contacts.isNotEmpty()) {
                Text("Saved contacts", color = TextMuted, style = MaterialTheme.typography.labelSmall)
                Spacer(Modifier.height(4.dp))
                contacts.take(6).forEach { contact ->
                    TextButton(
                        onClick = {
                            label = contact.name
                            selectedContactId = contact.id
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(contact.name, color = Cyan) }
                }
            }
            OutlinedTextField(
                value = label,
                onValueChange = {
                    label = it
                    selectedContactId = null
                },
                label = { Text("Participant label") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = subject,
                onValueChange = { subject = it },
                label = { Text("Purpose") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Switch(
                    checked = recordChoice,
                    onCheckedChange = { recordChoice = it },
                    colors = SwitchDefaults.colors(checkedThumbColor = Cyan, checkedTrackColor = Cyan.copy(alpha = 0.4f)),
                )
                Text("Record with consent", color = TextSecondary, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.weight(1f))
                Switch(
                    checked = inviteChoice,
                    onCheckedChange = { inviteChoice = it },
                    colors = SwitchDefaults.colors(checkedThumbColor = Cyan, checkedTrackColor = Cyan.copy(alpha = 0.4f)),
                )
                Text("Create invite", color = TextSecondary, style = MaterialTheme.typography.bodyMedium)
            }
            Spacer(Modifier.height(8.dp))
            Button(
                onClick = { viewModel.startCall(label, subject, selectedContactId, recordChoice, inviteChoice) },
                modifier = Modifier.fillMaxWidth(),
                enabled = !active && !busy,
                colors = ButtonDefaults.buttonColors(containerColor = Cyan),
            ) { Text("Connect through JARVIS", color = androidx.compose.ui.graphics.Color.Black) }
        }

        if (lastInvite != null) {
            Spacer(Modifier.height(12.dp))
            HudPanel(title = "App invite", modifier = Modifier.fillMaxWidth()) {
                Text(
                    lastInvite?.url ?: "",
                    color = TextMuted,
                    style = MaterialTheme.typography.labelSmall,
                    maxLines = 2,
                )
                KeyValueRow("Invitee", lastInvite?.contactName?.ifBlank { "app participant" } ?: "app participant")
                KeyValueRow("Token life", "${lastInvite?.expiresIn ?: 0}s")
                Spacer(Modifier.height(8.dp))
                HudAction(
                    label = "Share invite",
                    icon = Icons.Filled.Share,
                    onClick = {
                        val share = Intent(Intent.ACTION_SEND).apply {
                            type = "text/plain"
                            putExtra(Intent.EXTRA_TEXT, lastInvite?.url.orEmpty())
                        }
                        context.startActivity(Intent.createChooser(share, "Share JARVIS call invite"))
                    },
                    modifier = Modifier.fillMaxWidth(),
                    accent = Cyan,
                )
            }
        }

        Spacer(Modifier.height(14.dp))
        SectionLabel("Inbound screening")
        Spacer(Modifier.height(8.dp))
        HudPanel(modifier = Modifier.fillMaxWidth()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Answer and screen unknown callers", color = TextPrimary, style = MaterialTheme.typography.bodyMedium)
                    Text(
                        "Greets, asks purpose, checks approved contacts, and takes messages.",
                        color = TextMuted,
                        style = MaterialTheme.typography.labelSmall,
                    )
                }
                Switch(
                    checked = rules.screeningEnabled,
                    onCheckedChange = { viewModel.toggleScreening() },
                    enabled = !busy,
                    colors = SwitchDefaults.colors(checkedThumbColor = Cyan, checkedTrackColor = Cyan.copy(alpha = 0.4f)),
                )
            }
            KeyValueRow("Unknown callers", rules.unknownPolicy.replace('_', ' '))
            KeyValueRow("Approved action", rules.approvedAction.replace('_', ' '))
            KeyValueRow("Greeting", rules.greeting.ifBlank { "not set" })
        }

        Spacer(Modifier.height(14.dp))
        SectionLabel("Approved contacts")
        Spacer(Modifier.height(8.dp))
        HudPanel(modifier = Modifier.fillMaxWidth()) {
            OutlinedTextField(value = contactName, onValueChange = { contactName = it }, label = { Text("Name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(value = contactPhone, onValueChange = { contactPhone = it }, label = { Text("Phone") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Switch(
                    checked = approved,
                    onCheckedChange = { approved = it },
                    colors = SwitchDefaults.colors(checkedThumbColor = Cyan, checkedTrackColor = Cyan.copy(alpha = 0.4f)),
                )
                Text("Approved", color = TextSecondary, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.weight(1f))
                Button(
                    onClick = {
                        viewModel.saveContact(contactName, contactPhone, approved)
                        contactName = ""
                        contactPhone = ""
                    },
                    enabled = contactName.isNotBlank() && !busy,
                    colors = ButtonDefaults.buttonColors(containerColor = Cyan),
                ) { Text("Save", color = androidx.compose.ui.graphics.Color.Black) }
            }
            Spacer(Modifier.height(8.dp))
            if (contacts.isEmpty()) {
                EmptyState("No contacts yet", "Add a person JARVIS should recognise on inbound calls.")
            } else {
                contacts.take(8).forEach { contact ->
                    KeyValueRow(contact.name, if (contact.approved) "approved" else "screened", valueColor = if (contact.approved) Success else TextMuted)
                }
            }
        }

        Spacer(Modifier.height(14.dp))
        SectionLabel("Live conversation")
        Spacer(Modifier.height(8.dp))
        HudPanel(modifier = Modifier.fillMaxWidth()) {
            if (events.isEmpty()) {
                EmptyState("No live transcript", "Speech appears here while a call is active.")
            } else {
                events.takeLast(12).forEach { event -> TranscriptRow(event) }
            }
        }

        if (summary != null) {
            Spacer(Modifier.height(14.dp))
            SectionLabel("After-call explanation")
            Spacer(Modifier.height(8.dp))
            HudPanel(modifier = Modifier.fillMaxWidth()) {
                KeyValueRow("Contact", summary?.contactName?.ifBlank { "unnamed" } ?: "unnamed")
                KeyValueRow("Purpose", summary?.purpose?.ifBlank { "none" } ?: "none")
                KeyValueRow("Status", summary?.status ?: "unknown")
                KeyValueRow("Duration", "${summary?.durationSeconds ?: 0}s")
                KeyValueRow(
                    "Recording",
                    if (summary?.recording?.enabled == true) "enabled (${summary?.recording?.consent})" else "off",
                    valueColor = if (summary?.recording?.enabled == true) Amber else TextSecondary,
                )
                Spacer(Modifier.height(8.dp))
                Text(summary?.explanation.orEmpty(), color = TextPrimary, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.height(6.dp))
                Text(summary?.note.orEmpty(), color = TextMuted, style = MaterialTheme.typography.labelSmall)
            }
        }

        Spacer(Modifier.height(14.dp))
        SectionLabel("Call history")
        Spacer(Modifier.height(8.dp))
        HudPanel(modifier = Modifier.fillMaxWidth()) {
            if (history.isEmpty()) {
                EmptyState("No calls yet", "Calls and decisions are stored here after they happen.")
            } else {
                history.take(10).forEach { call ->
                    KeyValueRow(
                        label = call.contactName.ifBlank { call.roomName },
                        value = "${call.status} · ${formatTime(call.startedAt)}",
                        valueColor = if (call.status == "ended") TextSecondary else Cyan,
                    )
                }
            }
        }
    }
}

@Composable
private fun TranscriptRow(event: CallEvent) {
    val isCaller = event.role == "caller"
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.Top) {
        Text(
            if (isCaller) "CALLER" else if (event.type == "recording_status") "RECORD" else "JARVIS",
            color = if (isCaller) Amber else Cyan,
            style = MaterialTheme.typography.labelSmall,
            modifier = Modifier.padding(end = 8.dp),
        )
        Text(event.text.ifBlank { event.type }, color = TextPrimary, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
    }
}

private fun formatTime(epochSeconds: Long): String {
    if (epochSeconds <= 0) return "unknown"
    return SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(epochSeconds * 1000))
}
