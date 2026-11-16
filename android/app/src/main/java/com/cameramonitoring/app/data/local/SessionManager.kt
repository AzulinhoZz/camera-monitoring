package com.cameramonitoring.app.data.local

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKeys
import com.cameramonitoring.app.data.model.SessionData

open class SessionManager {

    private val prefs: SharedPreferences?
    @Volatile
    private var sessionEpochValue: Long = 0L

    constructor(context: Context) {
        this.prefs = createEncryptedPrefs(context)
    }

    protected constructor() {
        this.prefs = null
    }

    private fun createEncryptedPrefs(context: Context): SharedPreferences? {
        val fileName = "secure_session_prefs"
        return try {
            val masterKeyAlias = MasterKeys.getOrCreate(MasterKeys.AES256_GCM_SPEC)
            EncryptedSharedPreferences.create(
                fileName,
                masterKeyAlias,
                context,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
            )
        } catch (e: Exception) {
            Log.e("SessionManager", "Error creating EncryptedSharedPreferences, attempting reset", e)
            try {
                context.deleteSharedPreferences(fileName)
                val masterKeyAlias = MasterKeys.getOrCreate(MasterKeys.AES256_GCM_SPEC)
                EncryptedSharedPreferences.create(
                    fileName,
                    masterKeyAlias,
                    context,
                    EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                    EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
                )
            } catch (e2: Exception) {
                // Never fall back to plain SharedPreferences for tokens: fail closed instead.
                Log.e("SessionManager", "Secure session storage unavailable; sessions will not persist", e2)
                null
            }
        }
    }

    open fun saveSession(
        accessToken: String,
        refreshToken: String?,
        userId: String,
        userEmail: String?,
        fullName: String? = null,
        role: String? = null
    ) {
        // A token refresh may omit the role; keep the stored one instead of
        // silently downgrading a fleet admin to conductor.
        val effectiveRole = role ?: prefs?.getString(KEY_ROLE, null) ?: DEFAULT_ROLE
        prefs?.edit()
            ?.putString(KEY_ACCESS_TOKEN, accessToken)
            ?.putString(KEY_REFRESH_TOKEN, refreshToken ?: "")
            ?.putString(KEY_USER_ID, userId)
            ?.putString(KEY_USER_EMAIL, userEmail ?: "")
            ?.putString(KEY_FULL_NAME, fullName ?: "")
            ?.putString(KEY_ROLE, effectiveRole)
            ?.apply()
    }

    open fun updateProfile(fullName: String?, role: String?) {
        val editor = prefs?.edit() ?: return
        if (fullName != null) editor.putString(KEY_FULL_NAME, fullName)
        if (role != null) editor.putString(KEY_ROLE, role)
        editor.apply()
    }

    open fun getUserRole(): String = prefs?.getString(KEY_ROLE, null) ?: DEFAULT_ROLE

    open fun saveFCMToken(fcmToken: String) {
        prefs?.edit()?.putString(KEY_FCM_TOKEN, fcmToken)?.apply()
    }

    open fun getFCMToken(): String? {
        val token = prefs?.getString(KEY_FCM_TOKEN, null)
        return if (token.isNullOrBlank()) null else token
    }

    open fun getSession(): SessionData? {
        val token = prefs?.getString(KEY_ACCESS_TOKEN, null) ?: return null
        if (token.isBlank()) return null
        val refreshToken = prefs.getString(KEY_REFRESH_TOKEN, null)
        val userId = prefs.getString(KEY_USER_ID, "") ?: ""
        val userEmail = prefs.getString(KEY_USER_EMAIL, null)
        val fullName = prefs.getString(KEY_FULL_NAME, null)
        val role = prefs.getString(KEY_ROLE, null) ?: DEFAULT_ROLE

        return SessionData(
            accessToken = token,
            refreshToken = refreshToken,
            userId = userId,
            userEmail = userEmail,
            fullName = if (fullName.isNullOrBlank()) null else fullName,
            role = role
        )
    }

    open fun getAccessToken(): String? {
        val token = prefs?.getString(KEY_ACCESS_TOKEN, null) ?: return null
        return if (token.isBlank()) null else token
    }

    open fun isLoggedIn(): Boolean {
        val token = prefs?.getString(KEY_ACCESS_TOKEN, null)
        return !token.isNullOrBlank()
    }

    open fun clearSession() {
        sessionEpochValue += 1
        // The FCM token belongs to the device, not the session: keeping it lets
        // the next account re-register without waiting for a token refresh.
        val fcmToken = getFCMToken()
        prefs?.edit()?.clear()?.apply()
        if (fcmToken != null) {
            prefs?.edit()?.putString(KEY_FCM_TOKEN, fcmToken)?.apply()
        }
    }

    open fun sessionEpoch(): Long = sessionEpochValue

    companion object {
        @Volatile
        private var instance: SessionManager? = null

        fun getInstance(context: Context): SessionManager {
            return instance ?: synchronized(this) {
                instance ?: SessionManager(context.applicationContext).also { instance = it }
            }
        }

        private const val KEY_ACCESS_TOKEN = "access_token"
        private const val KEY_REFRESH_TOKEN = "refresh_token"
        private const val KEY_USER_ID = "user_id"
        private const val KEY_USER_EMAIL = "user_email"
        private const val KEY_FULL_NAME = "full_name"
        private const val KEY_ROLE = "role"
        private const val KEY_FCM_TOKEN = "fcm_token"
        private const val DEFAULT_ROLE = "conductor"
    }
}
