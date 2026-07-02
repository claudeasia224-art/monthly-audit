package com.findash.pro.ui.screens

import android.Manifest
import android.content.Context
import android.util.Size
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.navigation.NavController
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.common.InputImage
import org.json.JSONObject
import java.util.concurrent.Executors

@Composable
fun ScanQrScreen(navController: NavController) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var hasCamPerm by remember { mutableStateOf(false) }

    val launcher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasCamPerm = granted
    }

    LaunchedEffect(Unit) {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == android.content.pm.PackageManager.PERMISSION_GRANTED) {
            hasCamPerm = true
        } else {
            launcher.launch(Manifest.permission.CAMERA)
        }
    }

    if (hasCamPerm) {
        Box(modifier = Modifier.fillMaxSize()) {
            AndroidView(
                factory = { ctx ->
                    val previewView = PreviewView(ctx)
                    val executor = ContextCompat.getMainExecutor(ctx)
                    val cameraProviderFuture = ProcessCameraProvider.getInstance(ctx)

                    cameraProviderFuture.addListener({
                        val cameraProvider = cameraProviderFuture.get()
                        val preview = Preview.Builder().build().also {
                            it.setSurfaceProvider(previewView.surfaceProvider)
                        }

                        val imageAnalysis = ImageAnalysis.Builder()
                            .setTargetResolution(Size(1280, 720))
                            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                            .build()

                        val scanner = BarcodeScanning.getClient()
                        val analyzerExec = Executors.newSingleThreadExecutor()
                        // Guard against processing multiple frames after a successful scan
                        var scanned = false

                        imageAnalysis.setAnalyzer(analyzerExec) { imageProxy ->
                            if (!scanned) {
                                processImageProxy(scanner, imageProxy) { barcodeValue ->
                                    if (!scanned && barcodeValue != null) {
                                        scanned = true
                                        // ── Parse the JSON payload produced by the desktop ──
                                        // Desktop sends: {"host":"192.168.x.x","port":8000,"app":"FinDash Pro","version":"2.0"}
                                        // We need to store a clean "host:port" string for Retrofit.
                                        val ipPort = parseQrPayload(barcodeValue)
                                        if (ipPort != null) {
                                            val prefs = ctx.getSharedPreferences("findash_prefs", Context.MODE_PRIVATE)
                                            prefs.edit().putString("sync_ip_port", ipPort).apply()

                                            analyzerExec.shutdown()
                                            executor.execute {
                                                Toast.makeText(ctx, "✓ Linked to desktop at $ipPort", Toast.LENGTH_LONG).show()
                                                navController.popBackStack()
                                            }
                                        } else {
                                            // Not a FinDash QR — reset so user can try again
                                            scanned = false
                                            executor.execute {
                                                Toast.makeText(ctx, "Not a FinDash QR code — try again", Toast.LENGTH_SHORT).show()
                                            }
                                        }
                                    }
                                }
                            } else {
                                imageProxy.close()
                            }
                        }

                        try {
                            cameraProvider.unbindAll()
                            cameraProvider.bindToLifecycle(
                                lifecycleOwner,
                                CameraSelector.DEFAULT_BACK_CAMERA,
                                preview,
                                imageAnalysis
                            )
                        } catch (e: Exception) {
                            e.printStackTrace()
                        }
                    }, executor)

                    previewView
                },
                modifier = Modifier.fillMaxSize()
            )
        }
    } else {
        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text("Camera permission required to scan QR.")
        }
    }
}

/**
 * Parses the QR payload string produced by the desktop server.
 *
 * The desktop encodes a JSON object:
 *   {"host":"192.168.x.x","port":8000,"app":"FinDash Pro","version":"2.0"}
 *
 * Returns a "host:port" string suitable for use as a Retrofit base-URL prefix,
 * or null if the payload isn't a valid FinDash QR.
 */
private fun parseQrPayload(raw: String): String? {
    return try {
        val obj = JSONObject(raw)
        val host = obj.getString("host").trim()
        val port = obj.getInt("port")
        // Basic sanity: must look like an IP and a usable port
        if (host.isNotEmpty() && port in 1..65535) "$host:$port" else null
    } catch (_: Exception) {
        // Fallback: if the value is already a plain "host:port" string (legacy), accept it
        val colonIdx = raw.indexOf(':')
        if (colonIdx > 0 && colonIdx < raw.length - 1) raw.trim() else null
    }
}

@androidx.annotation.OptIn(androidx.camera.core.ExperimentalGetImage::class)
private fun processImageProxy(
    scanner: com.google.mlkit.vision.barcode.BarcodeScanner,
    imageProxy: ImageProxy,
    onSuccess: (String?) -> Unit
) {
    val mediaImage = imageProxy.image
    if (mediaImage != null) {
        val image = InputImage.fromMediaImage(mediaImage, imageProxy.imageInfo.rotationDegrees)
        scanner.process(image)
            .addOnSuccessListener { barcodes ->
                if (barcodes.isNotEmpty()) {
                    onSuccess(barcodes.firstOrNull()?.rawValue)
                }
            }
            .addOnCompleteListener {
                imageProxy.close()
            }
    } else {
        imageProxy.close()
    }
}
