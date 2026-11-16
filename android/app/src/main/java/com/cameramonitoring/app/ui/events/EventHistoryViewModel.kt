package com.cameramonitoring.app.ui.events

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.cameramonitoring.app.data.model.CameraEvent
import com.cameramonitoring.app.data.repository.EventRepository
import com.cameramonitoring.app.data.repository.StorageRepository
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface EventHistoryUiState {
    object Loading : EventHistoryUiState
    data class Success(
        val events: List<CameraEvent>,
        val evidenceUrls: Map<String, String> = emptyMap(),
        val clipUrls: Map<String, String> = emptyMap(),
        val mediaResolved: Boolean = false,
        val message: String? = null
    ) : EventHistoryUiState
    data class Error(val message: String) : EventHistoryUiState
}

class EventHistoryViewModel(
    private val eventRepository: EventRepository,
    private val storageRepository: StorageRepository
) : ViewModel() {

    private val _uiState = MutableStateFlow<EventHistoryUiState>(EventHistoryUiState.Loading)
    val uiState: StateFlow<EventHistoryUiState> = _uiState.asStateFlow()

    fun loadEvents(
        cameraId: String? = null,
        showLoading: Boolean = true,
        successMessage: String? = null
    ) {
        viewModelScope.launch {
            if (showLoading) {
                _uiState.value = EventHistoryUiState.Loading
            }
            val result = eventRepository.getEvents(cameraId)
            result.fold(
                onSuccess = { events ->
                    _uiState.value = EventHistoryUiState.Success(events, message = successMessage)
                    fetchMediaUrls(events)
                },
                onFailure = { ex ->
                    _uiState.value = EventHistoryUiState.Error(ex.message ?: "Error al cargar el historial de eventos")
                }
            )
        }
    }

    fun toggleProtection(eventId: String, currentProtected: Boolean) {
        viewModelScope.launch {
            val newProtected = !currentProtected
            storageRepository.setEventProtectionStatus(eventId, newProtected).fold(
                onSuccess = {
                    loadEvents(
                        showLoading = false,
                        successMessage = if (newProtected) "Evento protegido de la limpieza automática" else "Protección del evento eliminada"
                    )
                },
                onFailure = { showMessage("No se pudo actualizar la protección del evento") }
            )
        }
    }

    fun reviewEvent(eventId: String, reviewStatus: String) {
        viewModelScope.launch {
            eventRepository.reviewAlert(eventId, reviewStatus).fold(
                onSuccess = {
                    loadEvents(
                        showLoading = false,
                        successMessage = if (reviewStatus == "help_requested") {
                            "Se registró la solicitud de ayuda"
                        } else {
                            "Evento marcado como revisado"
                        }
                    )
                },
                onFailure = { showMessage("No se pudo guardar la revisión del evento") }
            )
        }
    }

    fun consumeMessage() {
        val currentState = _uiState.value as? EventHistoryUiState.Success ?: return
        _uiState.value = currentState.copy(message = null)
    }

    private fun showMessage(text: String) {
        val currentState = _uiState.value as? EventHistoryUiState.Success ?: return
        _uiState.value = currentState.copy(message = text)
    }

    private fun fetchMediaUrls(events: List<CameraEvent>) {
        viewModelScope.launch {
            val (evUrls, clUrls) = coroutineScope {
                val results = events.map { event ->
                    async {
                        val imageUrl = if (event.hasEvidence || event.evidencePath != null) {
                            eventRepository.getEventEvidence(event.id).getOrNull()?.signedUrl
                        } else null
                        val clipUrl = if (event.hasClip || event.clipPath != null) {
                            eventRepository.getEventClip(event.id).getOrNull()?.signedUrl
                        } else null
                        Triple(event.id, imageUrl, clipUrl)
                    }
                }.awaitAll()

                val evidence = mutableMapOf<String, String>()
                val clips = mutableMapOf<String, String>()
                results.forEach { (eventId, imageUrl, clipUrl) ->
                    imageUrl?.let { evidence[eventId] = it }
                    clipUrl?.let { clips[eventId] = it }
                }
                evidence to clips
            }

            val currentState = _uiState.value as? EventHistoryUiState.Success
            if (currentState != null) {
                _uiState.value = currentState.copy(
                    evidenceUrls = evUrls,
                    clipUrls = clUrls,
                    mediaResolved = true
                )
            }
        }
    }
}
