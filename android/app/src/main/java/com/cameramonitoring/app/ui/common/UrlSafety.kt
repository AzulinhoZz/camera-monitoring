package com.cameramonitoring.app.ui.common

import com.cameramonitoring.app.BuildConfig
import java.net.URI

/** Allows HTTPS media anywhere and cleartext media only in debug builds. */
fun isAllowedMediaUrl(url: String?): Boolean {
    if (url.isNullOrBlank()) return false
    return try {
        val uri = URI(url)
        when (uri.scheme?.lowercase()) {
            "https" -> !uri.host.isNullOrBlank()
            "http" -> BuildConfig.DEBUG && !uri.host.isNullOrBlank()
            else -> false
        }
    } catch (_: Exception) {
        false
    }
}
