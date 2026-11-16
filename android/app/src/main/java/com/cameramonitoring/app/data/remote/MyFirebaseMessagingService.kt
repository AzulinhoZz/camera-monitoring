package com.cameramonitoring.app.data.remote

import android.R
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.cameramonitoring.app.MainActivity
import com.cameramonitoring.app.data.local.SessionManager
import com.cameramonitoring.app.data.repository.AuthRepository
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import android.app.Notification as SystemNotification

class MyFirebaseMessagingService : FirebaseMessagingService() {

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        Log.i("FCM", "New FCM token received")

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

    override fun onMessageReceived(remoteMessage: RemoteMessage) {
        super.onMessageReceived(remoteMessage)
        Log.i("FCM", "Message received from FCM")

        val eventType = remoteMessage.data["event_type"]
        val title = remoteMessage.notification?.title
            ?: if (eventType == "gun_detected") "¡Posible arma detectada!" else "¡Alerta de Movimiento!"
        val body = remoteMessage.notification?.body
            ?: remoteMessage.data["description"]
            ?: if (eventType == "gun_detected") "Se detectó un posible arma en su cámara." else "Se detectó movimiento en su cámara."
        val cameraId = remoteMessage.data["camera_id"] ?: ""

        showNotification(title, body, cameraId)
    }

    private fun showNotification(title: String, body: String, cameraId: String) {
        val channelId = "camera_monitoring_alerts"
        val notificationId = System.currentTimeMillis().toInt()

        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("camera_id", cameraId)
        }

        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                channelId,
                "Alertas de Movimiento",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Notificaciones de movimiento y posibles armas"
                lockscreenVisibility = SystemNotification.VISIBILITY_PRIVATE
            }
            notificationManager.createNotificationChannel(channel)
        }

        // Lock screen and other apps see a generic message instead of the
        // camera name, event type and description.
        val publicNotification = NotificationCompat.Builder(this, channelId)
            .setSmallIcon(R.drawable.ic_dialog_alert)
            .setContentTitle("CameraMonitoring")
            .setContentText("Tienes una nueva alerta de seguridad")
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()

        val notification = NotificationCompat.Builder(this, channelId)
            .setSmallIcon(R.drawable.ic_dialog_alert)
            .setContentTitle(title)
            .setContentText(body)
            .setAutoCancel(true)
            .setContentIntent(pendingIntent)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(publicNotification)
            .build()

        try {
            NotificationManagerCompat.from(this).notify(notificationId, notification)
        } catch (e: SecurityException) {
            Log.e("FCM", "Permission missing for notification: ${e.message}")
        }
    }
}
