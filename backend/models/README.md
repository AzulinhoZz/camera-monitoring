# Modelo de detección de armas

`gun_detector.onnx` es un YOLOv8n entrenado para detectar `pistol` y `knife`
(salida `(1, 6, 8400)`, entrada 640x640).

- Origen: [Hugging Face - Suhas1805/Live_Anomaly_and_Weapon_Detection](https://huggingface.co/Suhas1805/Live_Anomaly_and_Weapon_Detection)
- Licencia declarada: Apache-2.0
- Archivo original: `Weapon_detection.onnx`
- SHA-256: `4647e83f5f010113b4971ebb35335ac28811f05b2f641b1694b185e7af323260`

El backend solo alerta por las clases incluidas en `GUN_DETECTION_ALERT_CLASSES`
(por defecto `pistol`). Para incluir cuchillos hay que añadir `knife` a esa
variable.

Advertencia: es un modelo de terceros y no es un sistema certificado de
seguridad. Puede producir falsos positivos y falsos negativos; úsalo como una
señal adicional y revisa siempre la evidencia.
