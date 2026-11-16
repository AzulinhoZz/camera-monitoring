package com.cameramonitoring.app.ui.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import android.os.Handler
import android.os.Looper
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.cameramonitoring.app.data.local.SessionManager
import com.cameramonitoring.app.data.remote.ApiClient
import com.cameramonitoring.app.data.repository.AuthRepository
import com.cameramonitoring.app.data.repository.CameraRepository
import com.cameramonitoring.app.data.repository.EventRepository
import com.cameramonitoring.app.data.repository.AdminRepository
import com.cameramonitoring.app.data.repository.StorageRepository
import com.cameramonitoring.app.ui.account.AccountScreen
import com.cameramonitoring.app.ui.admin.AdminPanelScreen
import com.cameramonitoring.app.ui.admin.AdminViewModel
import com.cameramonitoring.app.ui.auth.AuthViewModel
import com.cameramonitoring.app.ui.auth.LoginScreen
import com.cameramonitoring.app.ui.auth.RegisterScreen
import com.cameramonitoring.app.ui.auth.WelcomeScreen
import com.cameramonitoring.app.ui.cameras.AddCameraScreen
import com.cameramonitoring.app.ui.cameras.AddCameraViewModel
import com.cameramonitoring.app.ui.common.MainTab
import com.cameramonitoring.app.ui.dashboard.DashboardScreen
import com.cameramonitoring.app.ui.dashboard.DashboardViewModel
import com.cameramonitoring.app.ui.events.EventHistoryScreen
import com.cameramonitoring.app.ui.events.EventHistoryViewModel
import com.cameramonitoring.app.ui.storage.StorageManagementScreen
import com.cameramonitoring.app.ui.storage.StorageViewModel
import com.cameramonitoring.app.ui.stream.LiveStreamScreen
import com.cameramonitoring.app.ui.stream.LiveStreamViewModel

object Destinations {
    const val WELCOME = "welcome"
    const val LOGIN = "login"
    const val REGISTER = "register"
    const val DASHBOARD = "dashboard"
    const val ADD_CAMERA = "add_camera"
    const val STREAM = "stream/{cameraId}"
    const val EVENTS = "events"
    const val STORAGE = "storage"
    const val ACCOUNT = "account"
    const val ADMIN = "admin"

    fun streamRoute(cameraId: String) = "stream/$cameraId"
}

@Composable
fun AppNavigation(
    initialCameraId: String? = null,
    onInitialCameraConsumed: () -> Unit = {}
) {
    val context = LocalContext.current
    val navController = rememberNavController()

    val sessionManager = remember { SessionManager.getInstance(context) }
    val apiService = remember { ApiClient.getApiService(sessionManager) }

    val authRepository = remember { AuthRepository(apiService, sessionManager) }
    val cameraRepository = remember { CameraRepository(apiService) }
    val eventRepository = remember { EventRepository(apiService) }
    val storageRepository = remember { StorageRepository(apiService) }
    val adminRepository = remember { AdminRepository(apiService) }

    val authViewModel = remember { AuthViewModel(authRepository) }

    // Keep the singleton pointed at the current NavController and always navigate on the main thread.
    SideEffect {
        ApiClient.onSessionExpired = {
            Handler(Looper.getMainLooper()).post {
                authViewModel.onSessionExpired()
                navController.navigate(Destinations.WELCOME) {
                    popUpTo(0) { inclusive = true }
                }
            }
        }
    }
    val dashboardViewModel = remember { DashboardViewModel(cameraRepository) }
    val addCameraViewModel = remember { AddCameraViewModel(cameraRepository) }
    val liveStreamViewModel = remember { LiveStreamViewModel(cameraRepository, eventRepository) }
    val eventHistoryViewModel = remember { EventHistoryViewModel(eventRepository, storageRepository) }
    val storageViewModel = remember { StorageViewModel(storageRepository) }
    val adminViewModel = remember { AdminViewModel(adminRepository) }

    val userRole by authViewModel.userRole.collectAsState()

    // Refresh the profile at startup so role changes (e.g. a newly promoted
    // fleet admin) are visible without forcing a logout/login.
    LaunchedEffect(Unit) {
        authViewModel.refreshProfile()
    }

    val startDestination = if (authRepository.isLoggedIn()) Destinations.DASHBOARD else Destinations.WELCOME

    val navigateToTab: (MainTab) -> Unit = { tab ->
        val route = when (tab) {
            MainTab.CAMERAS -> Destinations.DASHBOARD
            MainTab.EVENTS -> Destinations.EVENTS
            MainTab.STORAGE -> Destinations.STORAGE
            MainTab.ACCOUNT -> Destinations.ACCOUNT
        }
        navController.navigate(route) {
            popUpTo(navController.graph.findStartDestination().id) { saveState = true }
            launchSingleTop = true
            restoreState = true
        }
    }

    NavHost(
        navController = navController,
        startDestination = startDestination
    ) {
        composable(Destinations.WELCOME) {
            WelcomeScreen(
                onLoginClick = { navController.navigate(Destinations.LOGIN) },
                onRegisterClick = { navController.navigate(Destinations.REGISTER) }
            )
        }

        composable(Destinations.LOGIN) {
            LoginScreen(
                viewModel = authViewModel,
                onLoginSuccess = {
                    navController.navigate(Destinations.DASHBOARD) {
                        popUpTo(Destinations.WELCOME) { inclusive = true }
                    }
                },
                onRegisterClick = { navController.navigate(Destinations.REGISTER) }
            )
        }

        composable(Destinations.REGISTER) {
            RegisterScreen(
                viewModel = authViewModel,
                onBackClick = { navController.popBackStack() },
                onRegisterSuccess = {
                    // With email confirmation enabled Supabase returns no session;
                    // send the user to login instead of an unauthenticated dashboard.
                    val destination = if (authRepository.isLoggedIn()) {
                        Destinations.DASHBOARD
                    } else {
                        Destinations.LOGIN
                    }
                    navController.navigate(destination) {
                        popUpTo(Destinations.WELCOME) { inclusive = true }
                    }
                }
            )
        }

        composable(Destinations.DASHBOARD) {
            DashboardScreen(
                viewModel = dashboardViewModel,
                userFullName = authViewModel.getUserFullName(),
                userEmail = authViewModel.getUserEmail(),
                onAddCameraClick = { navController.navigate(Destinations.ADD_CAMERA) },
                onCameraSelect = { cameraId -> navController.navigate(Destinations.streamRoute(cameraId)) },
                onNavigateTab = navigateToTab
            )
        }

        composable(Destinations.ADD_CAMERA) {
            AddCameraScreen(
                viewModel = addCameraViewModel,
                onBackClick = { navController.popBackStack() },
                onCameraAdded = {
                    navController.popBackStack()
                }
            )
        }

        composable(
            route = Destinations.STREAM,
            arguments = listOf(navArgument("cameraId") { type = NavType.StringType })
        ) { backStackEntry ->
            val cameraId = backStackEntry.arguments?.getString("cameraId") ?: ""
            LiveStreamScreen(
                cameraId = cameraId,
                viewModel = liveStreamViewModel,
                onBackClick = { navController.popBackStack() }
            )
        }

        composable(Destinations.EVENTS) {
            EventHistoryScreen(
                viewModel = eventHistoryViewModel,
                onNavigateTab = navigateToTab
            )
        }

        composable(Destinations.STORAGE) {
            StorageManagementScreen(
                viewModel = storageViewModel,
                onNavigateTab = navigateToTab
            )
        }

        composable(Destinations.ACCOUNT) {
            AccountScreen(
                userEmail = authViewModel.getUserEmail(),
                userFullName = authViewModel.getUserFullName(),
                isFleetAdmin = userRole == "administrador_flota",
                onNavigateTab = navigateToTab,
                onAdminClick = { navController.navigate(Destinations.ADMIN) },
                onLogoutClick = {
                    authViewModel.logout()
                    navController.navigate(Destinations.WELCOME) {
                        popUpTo(Destinations.DASHBOARD) { inclusive = true }
                    }
                }
            )
        }

        composable(Destinations.ADMIN) {
            AdminPanelScreen(
                viewModel = adminViewModel,
                onBackClick = { navController.popBackStack() }
            )
        }
    }

    LaunchedEffect(initialCameraId) {
        val cameraId = initialCameraId
        if (!cameraId.isNullOrBlank() && authRepository.isLoggedIn()) {
            navController.navigate(Destinations.streamRoute(cameraId))
        }
        if (!cameraId.isNullOrBlank()) {
            onInitialCameraConsumed()
        }
    }
}
