package com.cameramonitoring.app.ui.common

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.SdCard
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.sp

enum class MainTab { CAMERAS, EVENTS, STORAGE, ACCOUNT }

@Composable
fun AppBottomBar(
    selected: MainTab,
    onSelect: (MainTab) -> Unit,
    modifier: Modifier = Modifier
) {
    NavigationBar(
        modifier = modifier,
        containerColor = MaterialTheme.colorScheme.surface
    ) {
        NavigationBarItem(
            selected = selected == MainTab.CAMERAS,
            onClick = { onSelect(MainTab.CAMERAS) },
            icon = { Icon(Icons.Default.Videocam, contentDescription = null) },
            label = { Text("Mis cámaras", fontSize = 11.sp) }
        )
        NavigationBarItem(
            selected = selected == MainTab.EVENTS,
            onClick = { onSelect(MainTab.EVENTS) },
            icon = { Icon(Icons.Default.Notifications, contentDescription = null) },
            label = { Text("Alertas", fontSize = 11.sp) }
        )
        NavigationBarItem(
            selected = selected == MainTab.STORAGE,
            onClick = { onSelect(MainTab.STORAGE) },
            icon = { Icon(Icons.Default.SdCard, contentDescription = null) },
            label = { Text("Grabaciones", fontSize = 11.sp) }
        )
        NavigationBarItem(
            selected = selected == MainTab.ACCOUNT,
            onClick = { onSelect(MainTab.ACCOUNT) },
            icon = { Icon(Icons.Default.Person, contentDescription = null) },
            label = { Text("Mi cuenta", fontSize = 11.sp) }
        )
    }
}
