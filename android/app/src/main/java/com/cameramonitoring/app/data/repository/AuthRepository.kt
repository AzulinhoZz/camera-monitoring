package com.cameramonitoring.app.data.repository

import com.cameramonitoring.app.data.local.SessionManager
import com.cameramonitoring.app.data.model.FCMTokenRequest
import com.cameramonitoring.app.data.model.ForgotPasswordRequest
import com.cameramonitoring.app.data.model.LoginRequest
import com.cameramonitoring.app.data.model.RegisterRequest
import com.cameramonitoring.app.data.remote.ApiService
import com.google.gson.JsonParser
import retrofit2.Response
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

class AuthRepository(
    private val apiService: ApiService,
    private val sessionManager: SessionManager
) {
    suspend fun register(fullName: String, email: String, password: String): Result<String> {
        return try {
            val response = apiService.register(RegisterRequest(fullName, email, password))
            val body = response.body()
            if (response.isSuccessful && body != null) {
                val token = body.accessToken ?: body.session?.accessToken
                val refreshToken = body.refreshToken ?: body.session?.refreshToken
                if (!token.isNullOrBlank()) {
                    val saved = persistSession(
                        accessToken = token,
                        refreshToken = refreshToken,
                        userId = body.user?.id ?: "",
                        userEmail = body.user?.email ?: email,
                        fullName = body.user?.fullName ?: fullName,
                        role = body.user?.role
                    )
                    if (!saved) {
                        return Result.failure(Exception(SECURE_SESSION_ERROR))
                    }
                }
                Result.success(body.message ?: "Registro completado con éxito")
            } else {
                Result.failure(Exception(errorMessage(response, "Error al registrar cuenta")))
            }
        } catch (e: Exception) {
            Result.failure(friendlyFailure(e))
        }
    }

    suspend fun login(email: String, password: String): Result<Unit> {
        return try {
            val response = apiService.login(LoginRequest(email, password))
            val body = response.body()
            if (response.isSuccessful && body != null) {
                val token = body.accessToken ?: body.session?.accessToken
                val refreshToken = body.refreshToken ?: body.session?.refreshToken
                if (token.isNullOrBlank()) {
                    Result.failure(Exception("El servidor no devolvió un token de acceso"))
                } else if (!persistSession(
                        accessToken = token,
                        refreshToken = refreshToken,
                        userId = body.user?.id ?: "",
                        userEmail = body.user?.email ?: email,
                        fullName = body.user?.fullName,
                        role = body.user?.role
                    )
                ) {
                    Result.failure(Exception(SECURE_SESSION_ERROR))
                } else {
                    val fcmToken = sessionManager.getFCMToken()
                    if (!fcmToken.isNullOrBlank()) {
                        registerFCMToken(fcmToken)
                    }
                    Result.success(Unit)
                }
            } else {
                Result.failure(Exception(errorMessage(response, "No se pudo iniciar sesión")))
            }
        } catch (e: Exception) {
            Result.failure(friendlyFailure(e))
        }
    }

    suspend fun forgotPassword(email: String): Result<String> {
        return try {
            val response = apiService.forgotPassword(ForgotPasswordRequest(email))
            val body = response.body()
            if (response.isSuccessful && body != null) {
                Result.success(body.message)
            } else {
                Result.failure(Exception(errorMessage(response, "Error al solicitar restablecimiento de contraseña")))
            }
        } catch (e: Exception) {
            Result.failure(friendlyFailure(e))
        }
    }

    suspend fun registerFCMToken(fcmToken: String): Result<Unit> {
        sessionManager.saveFCMToken(fcmToken)
        return try {
            val response = apiService.registerFCMToken(FCMTokenRequest(fcmToken))
            if (response.isSuccessful) {
                Result.success(Unit)
            } else {
                Result.failure(Exception("Error al registrar FCM Token (${response.code()})"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun unregisterFCMToken(fcmToken: String): Result<Unit> {
        return try {
            val response = apiService.unregisterFCMToken(FCMTokenRequest(fcmToken))
            if (response.isSuccessful) {
                Result.success(Unit)
            } else {
                Result.failure(Exception("Error al desregistrar FCM Token"))
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    fun isLoggedIn(): Boolean = sessionManager.isLoggedIn()

    fun getUserEmail(): String? = sessionManager.getSession()?.userEmail

    fun getUserFullName(): String? = sessionManager.getSession()?.fullName

    fun getUserRole(): String = sessionManager.getUserRole()

    suspend fun refreshProfile(): Result<Unit> {
        if (!isLoggedIn()) return Result.failure(Exception("No hay una sesión activa"))
        return try {
            val response = apiService.getCurrentUser()
            val user = response.body()
            if (response.isSuccessful && user != null) {
                sessionManager.updateProfile(fullName = user.fullName, role = user.role)
                Result.success(Unit)
            } else {
                Result.failure(Exception("No se pudo actualizar el perfil (${response.code()})"))
            }
        } catch (e: Exception) {
            Result.failure(friendlyFailure(e))
        }
    }

    suspend fun logout() {
        val fcmToken = sessionManager.getFCMToken()
        try {
            if (!fcmToken.isNullOrBlank()) {
                unregisterFCMToken(fcmToken)
            }
            // Revoke the server-side session so a copied token stops working.
            apiService.logout()
        } catch (_: Exception) {
            // Local logout must succeed even if the server call fails.
        } finally {
            sessionManager.clearSession()
        }
    }

    private fun persistSession(
        accessToken: String,
        refreshToken: String?,
        userId: String,
        userEmail: String?,
        fullName: String?,
        role: String?
    ): Boolean {
        sessionManager.saveSession(
            accessToken = accessToken,
            refreshToken = refreshToken,
            userId = userId,
            userEmail = userEmail,
            fullName = fullName,
            role = role
        )
        return sessionManager.getAccessToken() == accessToken
    }

    private fun errorMessage(response: Response<*>, fallback: String): String {
        val detail = try {
            val raw = response.errorBody()?.string()
            if (raw.isNullOrBlank()) {
                null
            } else {
                JsonParser.parseString(raw).asJsonObject.get("detail")?.asString?.takeIf { it.isNotBlank() }
            }
        } catch (_: Exception) {
            null
        }
        if (!detail.isNullOrBlank()) return detail

        return when (val code = response.code()) {
            401 -> "Correo o contraseña incorrectos"
            403 -> "No tienes permiso para realizar esta acción"
            409 -> "Ya existe una cuenta con este correo electrónico"
            429 -> "Demasiados intentos. Espera un momento e inténtalo de nuevo"
            in 500..599 -> "El servidor no está disponible ($code). Inténtalo más tarde"
            else -> "$fallback ($code)"
        }
    }

    private fun friendlyFailure(error: Exception): Exception {
        if (error !is IOException) return error
        val message = when (error) {
            is UnknownHostException -> "No se pudo encontrar el servidor. Verifica tu conexión y la dirección del API."
            is ConnectException -> "No se pudo conectar con el servidor. Verifica que el API esté en ejecución."
            is SocketTimeoutException -> "El servidor tardó demasiado en responder. Inténtalo de nuevo."
            else -> "Error de conexión. Verifica tu red e inténtalo de nuevo."
        }
        return Exception(message)
    }

    private companion object {
        const val SECURE_SESSION_ERROR =
            "No se pudo guardar la sesión de forma segura en este dispositivo. Inténtalo de nuevo."
    }
}
