package com.clipcascade

import android.net.Uri
import android.security.KeyChain
import android.util.Base64
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

class ServerTlsModule(context: ReactApplicationContext) : ReactContextBaseJavaModule(context) {
    override fun getName() = "ServerTlsModule"

    @ReactMethod
    fun importBundle(uri: String, promise: Promise) {
        try {
            val bytes = requireNotNull(reactApplicationContext.contentResolver.openInputStream(Uri.parse(uri))) {
                "Unable to open CA bundle."
            }.use { stream ->
                val output = java.io.ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (true) {
                    val count = stream.read(buffer)
                    if (count == -1) break
                    require(output.size() + count <= 1024 * 1024) { "CA bundle exceeds 1 MiB." }
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            }
            val pem = ServerTls.certificates(bytes).joinToString("\n") { cert ->
                "-----BEGIN CERTIFICATE-----\n" +
                    Base64.encodeToString(cert.encoded, Base64.NO_WRAP).chunked(64).joinToString("\n") +
                    "\n-----END CERTIFICATE-----\n"
            }
            promise.resolve(pem)
        } catch (e: Exception) {
            promise.reject("CA_IMPORT_ERROR", "Cannot import CA bundle: ${e.message}", e)
        }
    }

    /** Opens the system picker for a certificate installed in Android's KeyChain. */
    @ReactMethod
    fun chooseClientCertificate(serverUrl: String, currentAlias: String, promise: Promise) {
        val activity = currentActivity
        if (activity == null) {
            promise.reject("CLIENT_CERT_ERROR", "Open ClipCascade to choose a client certificate.")
            return
        }
        val url = serverUrl.toHttpUrlOrNull()
        // Resolves null when cancelled or when no certificate is installed.
        KeyChain.choosePrivateKeyAlias(activity, { alias -> promise.resolve(alias) }, null, null,
            url?.host, url?.port ?: -1, currentAlias.ifBlank { null })
    }

    @ReactMethod
    fun configure(serverUrl: String, pem: String, clientAlias: String, promise: Promise) {
        try {
            // React methods run on the native modules thread, where KeyChain may block.
            ServerTls.configure(reactApplicationContext, serverUrl, pem, clientAlias)
            promise.resolve(null)
        } catch (e: Exception) {
            promise.reject("CA_CONFIG_ERROR", "Cannot configure server TLS: ${e.message}", e)
        }
    }
}
