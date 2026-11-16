package com.cameramonitoring.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import com.cameramonitoring.app.data.local.SessionManager
import com.cameramonitoring.app.data.remote.ApiClient
import com.cameramonitoring.app.data.repository.AuthRepository
import com.cameramonitoring.app.ui.navigation.AppNavigation
import com.cameramonitoring.app.ui.theme.CameraMonitoringTheme
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {

    private var pendingCameraId by mutableStateOf<String?>(null)

    private val requestPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { isGranted: Boolean ->
        if (isGranted) {
            Log.i("MainActivity", "Notification permission granted")
        } else {
            Log.w("MainActivity", "Notification permission denied")
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()

        pendingCameraId = intent?.getStringExtra(EXTRA_CAMERA_ID)
        requestNotificationPermission()
        initFCMToken()

        setContent {
            CameraMonitoringTheme {
                AppNavigation(
                    initialCameraId = pendingCameraId,
                    onInitialCameraConsumed = { pendingCameraId = null }
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        pendingCameraId = intent.getStringExtra(EXTRA_CAMERA_ID)
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    private fun initFCMToken() {
        try {
            FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
                if (task.isSuccessful && task.result != null) {
                    val token = task.result
                    Log.i("MainActivity", "FCM token retrieved")
                    val sessionManager = SessionManager.getInstance(applicationContext)
                    sessionManager.saveFCMToken(token)

                    if (sessionManager.isLoggedIn()) {
                        val apiService = ApiClient.getApiService(sessionManager)
                        val authRepository = AuthRepository(apiService, sessionManager)
                        CoroutineScope(Dispatchers.IO).launch {
                            authRepository.registerFCMToken(token)
                        }
                    }
                }
            }
        } catch (e: Exception) {
            Log.w("MainActivity", "FirebaseMessaging not initialized yet: ${e.message}")
        }
    }

    companion object {
        const val EXTRA_CAMERA_ID = "camera_id"
    }
}
