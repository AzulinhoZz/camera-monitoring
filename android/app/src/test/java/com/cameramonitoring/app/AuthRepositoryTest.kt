package com.cameramonitoring.app

import com.cameramonitoring.app.data.remote.ApiService
import com.cameramonitoring.app.data.repository.AuthRepository
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

class AuthRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var sessionManager: InMemorySessionManager
    private lateinit var repository: AuthRepository

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()

        sessionManager = InMemorySessionManager()
        sessionManager.token = null

        val apiService = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(ApiService::class.java)

        repository = AuthRepository(apiService, sessionManager)
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun registerPersistsNestedSession() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(201).setBody(
                """{
                    "message": "Registro completado",
                    "user": {"id": "user-2", "email": "new@test.com", "full_name": "Nuevo", "role": "conductor"},
                    "session": {"access_token": "new-access", "refresh_token": "new-refresh"}
                }"""
            )
        )

        val result = repository.register("Nuevo", "new@test.com", "password123")

        assertTrue(result.isSuccess)
        assertEquals("new-access", sessionManager.token)
        assertEquals("new-refresh", sessionManager.refreshTokenStr)
    }

    @Test
    fun registerWithoutSessionDoesNotFakeLogin() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(201).setBody(
                """{
                    "message": "Revisa tu correo",
                    "user": {"id": "user-3", "email": "confirm@test.com", "full_name": "Confirm", "role": "conductor"},
                    "session": null
                }"""
            )
        )

        val result = repository.register("Confirm", "confirm@test.com", "password123")

        assertTrue(result.isSuccess)
        assertNull(sessionManager.token)
    }

    @Test
    fun loginPersistsTopLevelToken() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """{
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "user": {"id": "user-1", "email": "user@test.com", "full_name": "Usuario", "role": "conductor"}
                }"""
            )
        )

        val result = repository.login("user@test.com", "password123")

        assertTrue(result.isSuccess)
        assertEquals("access-token", sessionManager.token)
        assertEquals("refresh-token", sessionManager.refreshTokenStr)
    }

    @Test
    fun loginPersistsFleetAdminRole() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """{
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "user": {"id": "user-1", "email": "admin@test.com", "full_name": "Admin", "role": "administrador_flota"}
                }"""
            )
        )

        val result = repository.login("admin@test.com", "password123")

        assertTrue(result.isSuccess)
        assertEquals("administrador_flota", sessionManager.savedRole)
        assertEquals("administrador_flota", repository.getUserRole())
    }

    @Test
    fun refreshProfileUpdatesRoleWithoutReplacingToken() = runBlocking {
        sessionManager.token = "valid-token"
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """{"id": "user-1", "email": "admin@test.com", "full_name": "Admin", "role": "administrador_flota"}"""
            )
        )

        val result = repository.refreshProfile()

        assertTrue(result.isSuccess)
        assertEquals("administrador_flota", repository.getUserRole())
        assertEquals("valid-token", sessionManager.token)
    }

    @Test
    fun loginSurfacesServerDetail() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(403).setBody(
                """{"detail": "Debes confirmar tu correo electrónico antes de iniciar sesión"}"""
            )
        )

        val result = repository.login("user@test.com", "password123")

        assertEquals(
            "Debes confirmar tu correo electrónico antes de iniciar sesión",
            result.exceptionOrNull()?.message
        )
    }

    @Test
    fun loginSurfacesServiceUnavailableDetail() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(503).setBody(
                """{"detail": "El servicio de autenticación no está disponible. Inténtalo más tarde."}"""
            )
        )

        val result = repository.login("user@test.com", "password123")

        assertEquals(
            "El servicio de autenticación no está disponible. Inténtalo más tarde.",
            result.exceptionOrNull()?.message
        )
    }
}
