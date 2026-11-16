package com.splatrail.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object Palette {
    val Background = Color(0xFF0B0D0D)
    val Surface = Color(0xFF141818)
    val SurfaceHigh = Color(0xFF1D2323)
    val Outline = Color(0xFF2C3434)
    val Text = Color(0xFFE8EDEC)
    val TextDim = Color(0xFF93A19F)
    val Accent = Color(0xFF7DD3FC)
    val Good = Color(0xFF4ADE80)
    val Marginal = Color(0xFFFACC15)
    val Rejected = Color(0xFFF87171)
    val Record = Color(0xFFFF4D3D)
    val Scrim = Color(0xB3080A0A)
}

private val Colors = darkColorScheme(
    primary = Palette.Accent,
    onPrimary = Color(0xFF05222E),
    secondary = Palette.Good,
    onSecondary = Color(0xFF052E14),
    background = Palette.Background,
    onBackground = Palette.Text,
    surface = Palette.Surface,
    onSurface = Palette.Text,
    surfaceVariant = Palette.SurfaceHigh,
    onSurfaceVariant = Palette.TextDim,
    surfaceContainer = Palette.Surface,
    surfaceContainerHigh = Palette.SurfaceHigh,
    surfaceContainerHighest = Palette.SurfaceHigh,
    outline = Palette.Outline,
    outlineVariant = Palette.Outline,
    error = Palette.Rejected,
)

@Composable
fun SplatrailTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = Colors, typography = Typography(), content = content)
}
