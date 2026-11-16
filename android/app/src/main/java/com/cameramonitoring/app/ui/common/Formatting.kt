package com.cameramonitoring.app.ui.common

import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

private val displayFormatter = DateTimeFormatter.ofPattern("dd/MM/yyyy HH:mm")

/** Hides user:password from RTSP URLs before they are shown in the UI. */
fun displayCameraUrl(url: String?): String {
    if (url.isNullOrBlank()) return ""
    val schemeEnd = url.indexOf("://")
    val credentialsEnd = url.indexOf('@', startIndex = if (schemeEnd >= 0) schemeEnd + 3 else 0)
    if (schemeEnd < 0 || credentialsEnd < 0) return url
    return url.substring(0, schemeEnd + 3) + "•••@" + url.substring(credentialsEnd + 1)
}

fun formatEventTimestamp(iso: String?): String {
    if (iso.isNullOrBlank()) return ""
    return try {
        val local = OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault())
        displayFormatter.format(local)
    } catch (e: Exception) {
        try {
            val local = LocalDateTime.parse(iso).atZone(ZoneId.systemDefault())
            displayFormatter.format(local)
        } catch (e2: Exception) {
            try {
                val local = Instant.parse(iso).atZone(ZoneId.systemDefault())
                displayFormatter.format(local)
            } catch (e3: Exception) {
                iso.take(19).replace("T", " ")
            }
        }
    }
}
