package ai.monid.freetools.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

// Dark-first palette; light follows the system. Contrast targets AA on surfaces.
private val DarkColors = darkColorScheme(
    primary = Color(0xFF8AB4FF),
    onPrimary = Color(0xFF0A1224),
    primaryContainer = Color(0xFF23365E),
    onPrimaryContainer = Color(0xFFD6E3FF),
    secondary = Color(0xFF7DE2D1),
    onSecondary = Color(0xFF003730),
    secondaryContainer = Color(0xFF1C4A43),
    onSecondaryContainer = Color(0xFFB2EFE4),
    tertiary = Color(0xFFFFC46B),
    onTertiary = Color(0xFF3F2A00),
    background = Color(0xFF0B1020),
    onBackground = Color(0xFFE6ECFF),
    surface = Color(0xFF111830),
    onSurface = Color(0xFFE6ECFF),
    surfaceVariant = Color(0xFF1C2542),
    onSurfaceVariant = Color(0xFFB9C4E4),
    outline = Color(0xFF4A5A8A),
    outlineVariant = Color(0xFF2A3554),
    error = Color(0xFFFF8A8A),
    onError = Color(0xFF3A0000),
    errorContainer = Color(0xFF4D1515),
    onErrorContainer = Color(0xFFFFDAD6),
    surfaceContainer = Color(0xFF141C36),
    surfaceContainerHigh = Color(0xFF1A2442),
)

private val LightColors = lightColorScheme(
    primary = Color(0xFF2F5BEA),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFDCE4FF),
    onPrimaryContainer = Color(0xFF00164B),
    secondary = Color(0xFF00796B),
    onSecondary = Color(0xFFFFFFFF),
    secondaryContainer = Color(0xFFB2EFE4),
    onSecondaryContainer = Color(0xFF00201C),
    tertiary = Color(0xFF8A5A00),
    onTertiary = Color(0xFFFFFFFF),
    background = Color(0xFFF6F8FF),
    onBackground = Color(0xFF101728),
    surface = Color(0xFFFFFFFF),
    onSurface = Color(0xFF101728),
    surfaceVariant = Color(0xFFE3E9FA),
    onSurfaceVariant = Color(0xFF40496A),
    outline = Color(0xFF7A86A8),
    outlineVariant = Color(0xFFD2DAF0),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFFFDAD6),
    onErrorContainer = Color(0xFF410002),
)

/** Provider accent colours (dark variant brighter for contrast on dark surfaces). */
fun providerColor(provider: String, dark: Boolean): Color = when (provider) {
    "tinyfish" -> if (dark) Color(0xFF3FE0C5) else Color(0xFF0B7A6B)
    "sft" -> if (dark) Color(0xFFB39DFF) else Color(0xFF5B3FD6)
    "defillama" -> if (dark) Color(0xFF7FB5FF) else Color(0xFF1F5FD6)
    else -> if (dark) Color(0xFFB9C4E4) else Color(0xFF40496A)
}

private val MonidTypography = Typography(
    headlineSmall = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.SemiBold,
        fontSize = 22.sp,
        lineHeight = 28.sp,
    ),
    titleMedium = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.SemiBold,
        fontSize = 16.sp,
        lineHeight = 22.sp,
    ),
    bodyMedium = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.Normal,
        fontSize = 14.sp,
        lineHeight = 20.sp,
    ),
    bodySmall = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.Normal,
        fontSize = 12.sp,
        lineHeight = 16.sp,
    ),
    labelSmall = TextStyle(
        fontFamily = FontFamily.SansSerif,
        fontWeight = FontWeight.SemiBold,
        fontSize = 11.sp,
        lineHeight = 14.sp,
        letterSpacing = 0.5.sp,
    ),
)

@Composable
fun MonidTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    val colors = if (darkTheme) DarkColors else LightColors
    MaterialTheme(
        colorScheme = colors,
        typography = MonidTypography,
        content = content,
    )
}
