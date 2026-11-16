package com.cameramonitoring.app.data.remote

import com.cameramonitoring.app.BuildConfig
import com.cameramonitoring.app.data.local.SessionManager
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.util.concurrent.TimeUnit

object ApiClient {

    private val baseUrl: String = BuildConfig.API_BASE_URL

    private var apiService: ApiService? = null

    @Volatile
    var onSessionExpired: (() -> Unit)? = null

    fun getApiService(
        sessionManager: SessionManager,
        onSessionExpired: (() -> Unit)? = null
    ): ApiService {
        if (onSessionExpired != null) {
            this.onSessionExpired = onSessionExpired
        }
        if (apiService == null) {
            val logging = HttpLoggingInterceptor().apply {
                level = if (BuildConfig.DEBUG) {
                    HttpLoggingInterceptor.Level.HEADERS
                } else {
                    HttpLoggingInterceptor.Level.NONE
                }
                redactHeader("Authorization")
                redactHeader("Cookie")
            }

            val authInterceptor = Interceptor { chain ->
                val originalRequest = chain.request()
                val token = sessionManager.getAccessToken()

                val requestBuilder = originalRequest.newBuilder()
                if (!token.isNullOrBlank()) {
                    requestBuilder.header("Authorization", "Bearer $token")
                }

                chain.proceed(requestBuilder.build())
            }

            val tokenAuthenticator = TokenAuthenticator(
                sessionManager = sessionManager,
                baseUrl = baseUrl,
                onSessionExpired = { this.onSessionExpired?.invoke() }
            )

            val okHttpClient = OkHttpClient.Builder()
                .addInterceptor(authInterceptor)
                .authenticator(tokenAuthenticator)
                .addInterceptor(logging)
                .connectTimeout(15, TimeUnit.SECONDS)
                .readTimeout(15, TimeUnit.SECONDS)
                .writeTimeout(15, TimeUnit.SECONDS)
                .build()

            val retrofit = Retrofit.Builder()
                .baseUrl(baseUrl)
                .client(okHttpClient)
                .addConverterFactory(GsonConverterFactory.create())
                .build()

            apiService = retrofit.create(ApiService::class.java)
        }
        return apiService!!
    }
}
