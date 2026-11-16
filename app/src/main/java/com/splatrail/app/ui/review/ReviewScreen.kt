package com.splatrail.app.ui.review

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.IosShare
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.splatrail.app.SplatrailApp
import com.splatrail.app.capture.PointCloudStore
import com.splatrail.app.data.KeyframeEntity
import com.splatrail.app.ui.theme.Palette
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ReviewScreen(sessionId: Long, onBack: () -> Unit, onExport: () -> Unit) {
    val app = LocalContext.current.applicationContext as SplatrailApp
    val repo = app.repository
    val session by repo.dao.observeSession(sessionId).collectAsStateWithLifecycle(initialValue = null)
    val keyframes by repo.dao.observeKeyframes(sessionId).collectAsStateWithLifecycle(initialValue = emptyList())
    // Reloaded when the session row changes, because the cloud is written when capture stops.
    val points by produceState<PointCloudStore?>(null, session?.pointCount) {
        value = withContext(Dispatchers.IO) { PointCloudStore.load(repo.pointsFile(sessionId)) }
    }
    var selected by remember { mutableStateOf(emptySet<Long>()) }
    val scope = rememberCoroutineScope()
    val toggle = { k: KeyframeEntity -> selected = if (k.id in selected) selected - k.id else selected + k.id }
    val marginal = keyframes.filter { it.quality != 0 }

    Scaffold(
        containerColor = Palette.Background,
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(session?.name ?: "", maxLines = 1, overflow = TextOverflow.Ellipsis)
                        val coverage = session?.coveragePercent?.let { "  ·  $it% coverage" } ?: ""
                        Text("${keyframes.size} frames$coverage", color = Palette.TextDim, fontSize = 13.sp)
                    }
                },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Background),
            )
        },
        bottomBar = {
            Row(
                Modifier.fillMaxWidth().background(Palette.Surface).padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (selected.isNotEmpty()) {
                    Button(
                        onClick = {
                            val doomed = keyframes.filter { it.id in selected }
                            selected = emptySet()
                            scope.launch { repo.deleteKeyframes(sessionId, doomed) }
                        },
                        colors = ButtonDefaults.buttonColors(containerColor = Palette.Rejected, contentColor = Color.Black),
                        modifier = Modifier.height(52.dp),
                    ) {
                        Icon(Icons.Filled.Delete, null)
                        Spacer(Modifier.width(8.dp))
                        Text("Delete ${selected.size}")
                    }
                    TextButton(onClick = { selected = emptySet() }) { Text("Clear") }
                } else if (marginal.isNotEmpty()) {
                    TextButton(onClick = { selected = marginal.map { it.id }.toSet() }) {
                        Text("Select ${marginal.size} marginal")
                    }
                }
                Spacer(Modifier.weight(1f))
                Button(onClick = onExport, enabled = keyframes.isNotEmpty(), modifier = Modifier.height(52.dp)) {
                    Icon(Icons.Filled.IosShare, null)
                    Spacer(Modifier.width(8.dp))
                    Text("Export")
                }
            }
        },
    ) { padding ->
        BoxWithConstraints(Modifier.fillMaxSize().padding(padding)) {
            val poseView: @Composable (Modifier) -> Unit = { m ->
                Box(m.clip(RoundedCornerShape(18.dp)).background(Palette.Surface)) {
                    PoseView(keyframes, points, session, selected, toggle, Modifier.fillMaxSize())
                    Text(
                        "Drag to orbit · pinch to zoom · tap a camera to select",
                        color = Palette.TextDim, fontSize = 12.sp,
                        modifier = Modifier.align(Alignment.BottomStart).padding(12.dp),
                    )
                }
            }
            val thumb: @Composable (KeyframeEntity, Modifier) -> Unit = { k, m ->
                Thumbnail(app, sessionId, k, k.id in selected, m) { toggle(k) }
            }
            if (maxWidth >= 600.dp) {
                // Unfolded: poses on the left, a grid of frames on the right.
                Row(Modifier.fillMaxSize().padding(12.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    poseView(Modifier.weight(1.3f).fillMaxHeight())
                    LazyVerticalGrid(
                        GridCells.Adaptive(120.dp), Modifier.weight(1f).fillMaxHeight(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) { items(keyframes, key = { it.id }) { thumb(it, Modifier.fillMaxWidth()) } }
                }
            } else {
                Column(Modifier.fillMaxSize()) {
                    poseView(Modifier.weight(1f).fillMaxWidth().padding(12.dp))
                    LazyRow(
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) { items(keyframes, key = { it.id }) { thumb(it, Modifier.width(132.dp)) } }
                }
            }
        }
    }
}

@Composable
private fun Thumbnail(app: SplatrailApp, sessionId: Long, k: KeyframeEntity, selected: Boolean, modifier: Modifier, onClick: () -> Unit) {
    val quality = if (k.quality == 0) Palette.Good else Palette.Marginal
    Box(
        modifier.aspectRatio(k.width.toFloat() / k.height).clip(RoundedCornerShape(10.dp))
            .background(Palette.SurfaceHigh)
            .border(if (selected) 3.dp else 0.dp, if (selected) Color.White else Color.Transparent, RoundedCornerShape(10.dp))
            .clickable(onClick = onClick),
    ) {
        AsyncImage(
            model = ImageRequest.Builder(LocalContext.current)
                .data(app.repository.imageFile(sessionId, k.fileName)).size(320).crossfade(true).build(),
            contentDescription = "Frame ${k.sequence}",
            contentScale = ContentScale.Crop,
            modifier = Modifier.fillMaxSize(),
        )
        Row(
            Modifier.align(Alignment.BottomStart).padding(6.dp).clip(RoundedCornerShape(6.dp))
                .background(Palette.Scrim).padding(horizontal = 6.dp, vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(7.dp).clip(RoundedCornerShape(50)).background(quality))
            Spacer(Modifier.width(5.dp))
            Text("#${k.sequence}", color = Palette.Text, fontSize = 11.sp)
        }
    }
}
