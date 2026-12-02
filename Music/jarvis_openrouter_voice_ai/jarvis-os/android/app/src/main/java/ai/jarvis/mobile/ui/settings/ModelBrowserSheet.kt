package ai.jarvis.mobile.ui.settings

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import ai.jarvis.mobile.core.network.ModelInfo
import ai.jarvis.mobile.ui.theme.Amber
import ai.jarvis.mobile.ui.theme.Cyan
import ai.jarvis.mobile.ui.theme.CyanBright
import ai.jarvis.mobile.ui.theme.CyanDim
import ai.jarvis.mobile.ui.theme.Danger
import ai.jarvis.mobile.ui.theme.Panel
import ai.jarvis.mobile.ui.theme.PanelLight
import ai.jarvis.mobile.ui.theme.Success
import ai.jarvis.mobile.ui.theme.TextMuted
import ai.jarvis.mobile.ui.theme.TextPrimary
import ai.jarvis.mobile.ui.theme.TextSecondary
import ai.jarvis.mobile.ui.theme.Void

private enum class ModelFilter { ALL, FREE, PAID }

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ModelBrowserSheet(
    state: ModelBrowserState,
    selected: String,
    onSelect: (String) -> Unit,
    onRefresh: () -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var query by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf(ModelFilter.ALL) }

    val visible = remember(state.models, query, filter) {
        val needle = query.trim().lowercase()
        state.models.filter { model ->
            val matchesFilter = when (filter) {
                ModelFilter.ALL -> true
                ModelFilter.FREE -> model.free
                ModelFilter.PAID -> !model.free
            }
            val matchesQuery = needle.isBlank() ||
                model.id.lowercase().contains(needle) ||
                model.name.lowercase().contains(needle) ||
                model.provider.lowercase().contains(needle)
            matchesFilter && matchesQuery
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = Panel,
        contentColor = TextPrimary,
        dragHandle = {
            Box(
                Modifier
                    .padding(top = 10.dp, bottom = 4.dp)
                    .width(44.dp)
                    .height(4.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(CyanDim.copy(alpha = 0.6f))
            )
        },
    ) {
        Column(
            Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.92f)
                .padding(horizontal = 16.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("MODEL BROWSER", style = MaterialTheme.typography.labelLarge, color = CyanBright)
                    Text(
                        if (state.loaded) {
                            "${state.models.size} models · ${state.freeCount} free · ${state.paidCount} paid"
                        } else {
                            "Live OpenRouter catalogue"
                        },
                        style = MaterialTheme.typography.labelSmall,
                        color = TextMuted,
                    )
                }
                if (state.loading) {
                    CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 1.5.dp, color = Cyan)
                } else {
                    IconButton(onClick = onRefresh) {
                        Icon(Icons.Filled.Refresh, contentDescription = "Refresh model list", tint = Cyan)
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true,
                placeholder = { Text("Search name, provider, or model ID") },
                leadingIcon = { Icon(Icons.Filled.Search, contentDescription = null, tint = TextMuted) },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
                colors = OutlinedTextFieldDefaultsColors(),
            )

            Spacer(Modifier.height(9.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                FilterChip("All", filter == ModelFilter.ALL) { filter = ModelFilter.ALL }
                FilterChip("Free", filter == ModelFilter.FREE) { filter = ModelFilter.FREE }
                FilterChip("Paid", filter == ModelFilter.PAID) { filter = ModelFilter.PAID }
            }

            state.error?.let { message ->
                Spacer(Modifier.height(8.dp))
                Text(message, style = MaterialTheme.typography.labelSmall, color = Danger)
                Text(
                    "Start the backend or check the link in Settings, then refresh.",
                    style = MaterialTheme.typography.labelSmall,
                    color = TextMuted,
                )
            }

            Spacer(Modifier.height(6.dp))
            LazyColumn(Modifier.weight(1f)) {
                item {
                    DefaultModelRow(
                        serverDefault = state.defaultModel,
                        selected = selected.isBlank(),
                        onClick = {
                            onSelect("")
                            onDismiss()
                        },
                    )
                    HorizontalDivider(color = CyanDim.copy(alpha = 0.25f))
                }
                if (visible.isEmpty() && state.loaded) {
                    item {
                        Text(
                            "No model matches that search.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = TextMuted,
                            modifier = Modifier.padding(vertical = 18.dp),
                        )
                    }
                }
                items(visible, key = { it.id }) { model ->
                    ModelRow(
                        model = model,
                        selected = model.id == selected,
                        onClick = {
                            onSelect(model.id)
                            onDismiss()
                        },
                    )
                    HorizontalDivider(color = CyanDim.copy(alpha = 0.14f))
                }
                item { Spacer(Modifier.height(18.dp)) }
            }
        }
    }
}

@Composable
private fun DefaultModelRow(
    serverDefault: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(if (selected) Cyan.copy(alpha = 0.10f) else Color.Transparent)
            .clickable(onClick = onClick)
            .padding(vertical = 11.dp, horizontal = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text("Server default", style = MaterialTheme.typography.titleMedium, color = TextPrimary)
            Text(
                serverDefault.ifBlank { "Uses the backend's configured model" },
                style = MaterialTheme.typography.labelSmall,
                color = TextMuted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (selected) Icon(Icons.Filled.CheckCircle, contentDescription = "Selected", tint = Success)
    }
}

@Composable
private fun ModelRow(
    model: ModelInfo,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(if (selected) Cyan.copy(alpha = 0.10f) else Color.Transparent)
            .border(
                1.dp,
                if (selected) Cyan.copy(alpha = 0.35f) else Color.Transparent,
                RoundedCornerShape(10.dp),
            )
            .clickable(onClick = onClick)
            .padding(vertical = 10.dp, horizontal = 8.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    model.name.ifBlank { model.id },
                    style = MaterialTheme.typography.titleMedium,
                    color = TextPrimary,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false),
                )
                Spacer(Modifier.width(6.dp))
                Tag(if (model.free) "FREE" else "PAID", if (model.free) Success else Amber)
            }
            Text(
                model.id,
                style = MaterialTheme.typography.labelSmall,
                color = TextSecondary,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Spacer(Modifier.height(4.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                model.intelligenceIndex?.let { Tag("II ${"%.1f".format(it)}", Cyan) }
                if (model.tools) Tag("tools", CyanDim)
                if (model.reasoning) Tag("reasoning", CyanDim)
                if (model.vision) Tag("vision", CyanDim)
                if (model.contextLength > 0) Tag(context(model.contextLength), TextMuted)
            }
            if (!model.free && model.promptUsdPerMillion > 0) {
                Text(
                    "$${trimPrice(model.promptUsdPerMillion)} in / $${trimPrice(model.completionUsdPerMillion)} out per 1M tokens",
                    style = MaterialTheme.typography.labelSmall,
                    color = TextMuted,
                )
            }
        }
        if (selected) {
            Spacer(Modifier.width(6.dp))
            Icon(Icons.Filled.CheckCircle, contentDescription = "Selected", tint = Success)
        }
    }
}

@Composable
private fun Tag(text: String, color: Color) {
    Box(
        Modifier
            .clip(RoundedCornerShape(5.dp))
            .border(1.dp, color.copy(alpha = 0.5f), RoundedCornerShape(5.dp))
            .padding(horizontal = 5.dp, vertical = 1.dp),
    ) {
        Text(text, style = MaterialTheme.typography.labelSmall, color = color, maxLines = 1)
    }
}

@Composable
private fun FilterChip(label: String, selected: Boolean, onClick: () -> Unit) {
    Box(
        Modifier
            .clip(RoundedCornerShape(9.dp))
            .background(if (selected) Cyan.copy(alpha = 0.16f) else PanelLight.copy(alpha = 0.4f))
            .border(
                1.dp,
                if (selected) Cyan.copy(alpha = 0.55f) else CyanDim.copy(alpha = 0.25f),
                RoundedCornerShape(9.dp),
            )
            .clickable(onClick = onClick)
            .padding(horizontal = 13.dp, vertical = 6.dp),
    ) {
        Text(
            label,
            style = MaterialTheme.typography.labelSmall,
            color = if (selected) Cyan else TextMuted,
        )
    }
}

@Composable
private fun OutlinedTextFieldDefaultsColors() = androidx.compose.material3.OutlinedTextFieldDefaults.colors(
    focusedBorderColor = Cyan.copy(alpha = 0.6f),
    unfocusedBorderColor = CyanDim.copy(alpha = 0.35f),
    focusedContainerColor = Void,
    unfocusedContainerColor = Void,
    cursorColor = Cyan,
    focusedTextColor = TextPrimary,
    unfocusedTextColor = TextPrimary,
    focusedLabelColor = Cyan,
    unfocusedLabelColor = TextMuted,
)

private fun context(length: Long): String = when {
    length >= 1_000_000 -> "${length / 1_000_000}M ctx"
    length >= 1_000 -> "${length / 1_000}K ctx"
    else -> "$length ctx"
}

private fun trimPrice(value: Double): String {
    val text = "%.3f".format(value).trimEnd('0').trimEnd('.')
    return if (text.isBlank() || text == "0") "0" else text
}
