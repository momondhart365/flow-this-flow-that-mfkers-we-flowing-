package ai.monid.freetools.ui

import ai.monid.freetools.R
import ai.monid.freetools.data.MappedError
import ai.monid.freetools.model.FieldType
import ai.monid.freetools.model.FormField
import ai.monid.freetools.model.RunRecord
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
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
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ToolFormSheet(
    vm: ToolFormViewModel,
    onDismiss: () -> Unit,
    onCopied: () -> Unit = {},
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val haptics = LocalHapticFeedback.current
    val clipboard = LocalClipboardManager.current
    var copied by remember { mutableStateOf(false) }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 28.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = vm.spec.displayName,
                        style = MaterialTheme.typography.headlineSmall,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        text = vm.spec.endpoint,
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                FreeBadge()
            }
            Spacer(Modifier.height(4.dp))
            Text(
                text = vm.spec.description,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (vm.spec.quota.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = stringResource(R.string.quota_label, vm.spec.quota),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.outline,
                )
            }
            Spacer(Modifier.height(10.dp))
            HorizontalDivider()
            Spacer(Modifier.height(10.dp))

            if (state.loadingSchema) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(6.dp))
                Text(
                    text = stringResource(R.string.form_loading_schema),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else {
                if (!state.schemaFromInspect) {
                    Text(
                        text = stringResource(R.string.form_no_schema),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.tertiary,
                    )
                    Spacer(Modifier.height(6.dp))
                }
                state.fields.forEach { field ->
                    FieldEditor(
                        field = field,
                        value = state.values[field.name].orEmpty(),
                        error = state.errors[field.name],
                        enabled = !state.running,
                        onValueChange = { value -> vm.onValueChange(field.name, value) },
                    )
                    Spacer(Modifier.height(8.dp))
                }
                if (state.fields.isEmpty()) {
                    Text(
                        text = stringResource(R.string.form_schema_ready),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(8.dp))
                }
            }

            Text(
                text = stringResource(R.string.form_max_cost_note),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.secondary,
            )
            Spacer(Modifier.height(10.dp))

            Button(
                onClick = {
                    haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                    copied = false
                    vm.run()
                },
                enabled = !state.running && !state.loadingSchema,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
            ) {
                if (state.running) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp,
                        color = MaterialTheme.colorScheme.onPrimary,
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(stringResource(R.string.form_running))
                } else {
                    Text(stringResource(R.string.form_run))
                }
            }

            AnimatedVisibility(visible = state.error != null) {
                state.error?.let { error ->
                    Spacer(Modifier.height(10.dp))
                    ErrorCard(error = error, onDismiss = vm::dismissError)
                }
            }

            AnimatedVisibility(visible = state.result != null) {
                state.result?.let { record ->
                    Spacer(Modifier.height(12.dp))
                    ResultCard(
                        record = record,
                        copied = copied,
                        onCopy = {
                            clipboard.setText(AnnotatedString(record.outputText))
                            haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                            copied = true
                            onCopied()
                        },
                    )
                }
            }
        }
    }
}

@Composable
private fun FieldEditor(
    field: FormField,
    value: String,
    error: String?,
    enabled: Boolean,
    onValueChange: (String) -> Unit,
) {
    val label = if (field.required) field.title + " *" else field.title

    when (field.type) {
        FieldType.BOOLEAN -> {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(text = label, style = MaterialTheme.typography.bodyMedium)
                    if (field.description.isNotBlank()) {
                        Text(
                            text = field.description,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                Switch(
                    checked = value.equals("true", ignoreCase = true),
                    onCheckedChange = { checked -> onValueChange(checked.toString()) },
                    enabled = enabled,
                )
            }
        }

        FieldType.ENUM -> {
            Text(text = label, style = MaterialTheme.typography.bodyMedium)
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                field.options.forEach { option ->
                    FilterChip(
                        selected = value == option,
                        onClick = { onValueChange(option) },
                        label = { Text(option) },
                        enabled = enabled,
                    )
                }
            }
            if (!error.isNullOrBlank()) {
                Text(text = error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.labelSmall)
            }
        }

        FieldType.NUMBER -> OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            label = { Text(label) },
            placeholder = field.placeholder.takeIf { it.isNotBlank() }?.let { { Text(it) } },
            supportingText = supportingText(field, error),
            isError = !error.isNullOrBlank(),
            enabled = enabled,
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            modifier = Modifier.fillMaxWidth(),
        )

        FieldType.MULTILINE, FieldType.JSON -> OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            label = { Text(label) },
            placeholder = field.placeholder.takeIf { it.isNotBlank() }?.let { { Text(it) } },
            supportingText = supportingText(field, error),
            isError = !error.isNullOrBlank(),
            enabled = enabled,
            minLines = if (field.type == FieldType.JSON) 4 else 3,
            maxLines = 10,
            textStyle = if (field.type == FieldType.JSON) {
                MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace)
            } else {
                MaterialTheme.typography.bodyMedium
            },
            modifier = Modifier.fillMaxWidth(),
        )

        FieldType.TEXT -> OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            label = { Text(label) },
            placeholder = field.placeholder.takeIf { it.isNotBlank() }?.let { { Text(it) } },
            supportingText = supportingText(field, error),
            isError = !error.isNullOrBlank(),
            enabled = enabled,
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun supportingText(field: FormField, error: String?): (@Composable () -> Unit)? {
    val text = error?.takeIf { it.isNotBlank() }
        ?: field.description.takeIf { it.isNotBlank() }
        ?: if (field.isArray) stringResource(R.string.form_array_hint) else null
    if (text == null) return null
    return { Text(text) }
}

@Composable
private fun ErrorCard(error: MappedError, onDismiss: () -> Unit) {
    Card(
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.errorContainer,
            contentColor = MaterialTheme.colorScheme.onErrorContainer,
        ),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(text = error.title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(4.dp))
            Text(text = error.message, style = MaterialTheme.typography.bodySmall)
            Spacer(Modifier.height(4.dp))
            Text(
                text = stringResource(R.string.error_next_step, error.nextStep),
                style = MaterialTheme.typography.labelSmall,
            )
            Spacer(Modifier.height(6.dp))
            TextButton(onClick = onDismiss) { Text(stringResource(R.string.error_dismiss)) }
        }
    }
}

@Composable
private fun ResultCard(record: RunRecord, copied: Boolean, onCopy: () -> Unit) {
    Card(
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = stringResource(R.string.result_title),
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                OutlinedButton(onClick = onCopy) { Text(stringResource(R.string.result_copy)) }
            }
            if (copied) {
                Text(
                    text = stringResource(R.string.result_copied),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.secondary,
                )
            }
            Text(
                text = stringResource(R.string.result_cost, String.format(java.util.Locale.US, "%.4f", record.costUsd)),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                text = record.outputText.ifBlank { stringResource(R.string.result_empty) },
                style = MaterialTheme.typography.bodySmall,
                fontFamily = FontFamily.Monospace,
                color = MaterialTheme.colorScheme.onSurface,
            )
        }
    }
}
