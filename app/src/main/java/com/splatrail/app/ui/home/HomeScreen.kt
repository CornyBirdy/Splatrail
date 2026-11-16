package com.splatrail.app.ui.home

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FabPosition
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import coil.compose.AsyncImage
import com.splatrail.app.SplatrailApp
import com.splatrail.app.data.SessionSummary
import com.splatrail.app.ui.theme.Palette
import kotlinx.coroutines.launch
import java.text.DateFormat
import java.util.Date

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(onNewScan: () -> Unit, onOpen: (Long) -> Unit, onSettings: () -> Unit) {
    val app = LocalContext.current.applicationContext as SplatrailApp
    val sessions by app.repository.dao.observeSummaries().collectAsStateWithLifecycle(initialValue = null)
    val scope = rememberCoroutineScope()
    var menuFor by remember { mutableStateOf<SessionSummary?>(null) }

    Scaffold(
        containerColor = Palette.Background,
        topBar = {
            TopAppBar(
                title = { Text("Splatrail", fontWeight = FontWeight.SemiBold) },
                actions = { IconButton(onClick = onSettings) { Icon(Icons.Filled.Settings, "Capture settings") } },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Background),
            )
        },
        floatingActionButton = {
            ExtendedFloatingActionButton(
                onClick = onNewScan,
                icon = { Icon(Icons.Filled.Add, null) },
                text = { Text("New scan", fontSize = 16.sp) },
                containerColor = Palette.Accent,
                contentColor = Palette.Background,
                modifier = Modifier.height(64.dp),
            )
        },
        floatingActionButtonPosition = FabPosition.Center,
    ) { padding ->
        val list = sessions
        when {
            list == null -> Unit
            list.isEmpty() -> Column(
                Modifier.fillMaxSize().padding(padding).padding(40.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("No scans yet", fontSize = 20.sp, color = Palette.Text)
                Spacer(Modifier.height(8.dp))
                Text(
                    "Walk around something while recording. Every photo stays pinned in the air where you took it, so the gaps are easy to see.",
                    color = Palette.TextDim, textAlign = TextAlign.Center,
                )
            }
            else -> LazyVerticalGrid(
                // One column folded, two or three on the inner display.
                columns = GridCells.Adaptive(minSize = 260.dp),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 110.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxSize().padding(padding),
            ) {
                items(list, key = { it.id }) { s ->
                    SessionCard(s, app, onClick = { onOpen(s.id) }, onLongClick = { menuFor = s })
                }
            }
        }
    }

    menuFor?.let { s ->
        var name by remember(s.id) { mutableStateOf(s.name) }
        AlertDialog(
            onDismissRequest = { menuFor = null },
            title = { Text("Scan") },
            text = { OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name") }) },
            confirmButton = {
                TextButton(onClick = {
                    scope.launch { app.repository.dao.rename(s.id, name.trim().ifEmpty { s.name }) }
                    menuFor = null
                }) { Text("Rename") }
            },
            dismissButton = {
                TextButton(onClick = {
                    scope.launch { app.repository.deleteSession(s.id) }
                    menuFor = null
                }) { Text("Delete scan", color = Palette.Rejected) }
            },
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SessionCard(s: SessionSummary, app: SplatrailApp, onClick: () -> Unit, onLongClick: () -> Unit) {
    Column(
        Modifier.clip(RoundedCornerShape(18.dp)).background(Palette.Surface)
            .combinedClickable(onClick = onClick, onLongClick = onLongClick, onLongClickLabel = "Rename or delete"),
    ) {
        Box(Modifier.fillMaxWidth().aspectRatio(16f / 9f).background(Palette.SurfaceHigh)) {
            s.coverFile?.let {
                AsyncImage(
                    model = app.repository.imageFile(s.id, it), contentDescription = null,
                    contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize(),
                )
            }
        }
        Column(Modifier.padding(14.dp)) {
            Text(s.name, color = Palette.Text, fontSize = 16.sp, fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Spacer(Modifier.height(2.dp))
            val date = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(s.createdAt))
            val coverage = s.coveragePercent?.let { "  ·  $it% coverage" } ?: ""
            Text("${s.keyframeCount} frames$coverage  ·  $date", color = Palette.TextDim, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}
