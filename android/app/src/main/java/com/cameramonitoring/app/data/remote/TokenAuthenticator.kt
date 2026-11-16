package com.cameramonitoring.app.data.remote

import android.util.Log
import com.cameramonitoring.app.data.local.SessionManager
import com.cameramonitoring.app.data.model.RefreshRequest
import okhttp3.Authenticator
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.Route
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.io.IOException

class TokenAuthenticator(
    private val sessionManager: SessionManager,
    private val baseUrl: String,
    private val onSessionExpired: (() -> Unit)? = null
) : Authenticator {

    private val baseHost: String? = baseUrl.toHttpUrlOrNull()?.host
    private val authPaths = setOf("/auth/login", "/auth/refresh", "/auth/register", "/auth/forgot-password")

    private val refreshApiService: ApiService by lazy {
        val client = OkHttpClient.Builder().build()
        Retrofit.Builder()
            .baseUrl(baseUrl)
            .client(client)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(ApiService::class.java)
    }

    override fun authenticate(route: Route?, response: Response): Request? {
        val requestUrl = response.request.url

        // Never attempt token refresh for the auth endpoints themselves, and only
        // trust the check when the 401 comes from our own API host.
        if (requestUrl.encodedPath in authPaths && (baseHost == null || requestUrl.host == baseHost)) {
            return null
        }

        // Avoid infinite loops - retry at most once
        if (responseCount(response) >= 2) {
            Log.w("TokenAuthenticator", "Request failed twice with 401. Aborting retry.")
            return null
        }

        synchronized(this) {
            val epoch = sessionManager.sessionEpoch()
            val currentToken = sessionManager.getAccessToken()
            val requestToken = response.request.header("Authorization")?.replace("Bearer ", "")

            // If another thread already refreshed the token, use it immediately
            if (!currentToken.isNullOrBlank() && currentToken != requestToken) {
                return response.request.newBuilder()
                    .header("Authorization", "Bearer $currentToken")
                    .build()
            }

            val refreshToken = sessionManager.getSession()?.refreshToken
            if (refreshToken.isNullOrBlank()) {
                Log.w("TokenAuthenticator", "No refresh token available. Clearing session.")
                handleRefreshFailure(epoch)
                return null
            }

            return try {
                val refreshCall = refreshApiService.refreshTokenSync(RefreshRequest(refreshToken))
                val refreshResponse = refreshCall.execute()

                if (refreshResponse.isSuccessful && refreshResponse.body() != null) {
                    val body = refreshResponse.body()!!
                    val newAccessToken = body.accessToken
                    if (sessionManager.sessionEpoch() != epoch) {
                        // Logout (or a new login) happened while the refresh was in flight.
                        Log.i("TokenAuthenticator", "Session changed during refresh; discarding result")
                        null
                    } else if (!newAccessToken.isNullOrBlank()) {
                        Log.i("TokenAuthenticator", "Token refreshed successfully")
                        sessionManager.saveSession(
                            accessToken = newAccessToken,
                            refreshToken = body.refreshToken ?: refreshToken,
                            userId = body.user?.id ?: sessionManager.getSession()?.userId ?: "",
                            userEmail = body.user?.email ?: sessionManager.getSession()?.userEmail,
                            fullName = sessionManager.getSession()?.fullName,
                            role = body.user?.role ?: sessionManager.getSession()?.role
                        )

                        response.request.newBuilder()
                            .header("Authorization", "Bearer $newAccessToken")
                            .build()
                    } else {
                        handleRefreshFailure(epoch)
                        null
                    }
                } else {
                    val code = refreshResponse.code()
                    Log.w("TokenAuthenticator", "Token refresh request rejected with code: $code")
                    if (code >= 500 || code == 429) {
                        // Auth service outage or throttling: keep the session so a
                        // later request can retry instead of logging the user out.
                        null
                    } else {
                        handleRefreshFailure(epoch)
                        null
                    }
                }
            } catch (e: IOException) {
                Log.e("TokenAuthenticator", "Network exception during token refresh", e)
                null
            }
        }
    }

    private fun handleRefreshFailure(epoch: Long) {
        if (sessionManager.sessionEpoch() != epoch) {
            return
        }
        sessionManager.clearSession()
        onSessionExpired?.invoke()
    }

    private fun responseCount(response: Response): Int {
        var count = 1
        var prior = response.priorResponse
        while (prior != null) {
            count++
            prior = prior.priorResponse
        }
        return count
    }
}
