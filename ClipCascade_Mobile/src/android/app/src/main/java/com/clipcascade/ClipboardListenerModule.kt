// android\app\src/main/java/com/clipcascade/ClipboardListenerModule.kt
package com.clipcascade

import android.content.ClipboardManager
import android.content.Context
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.WritableMap
import com.facebook.react.modules.core.DeviceEventManagerModule

/**
 * Explicit clipboard capture only.
 *
 * READ_LOGS + overlay floating activity are intentionally removed.
 * Use share intents, Quick Settings tile, or the "Share clipboard now"
 * notification action instead of invasive logcat monitoring.
 */
class ClipboardListenerModule(reactContext: ReactApplicationContext) :
    ReactContextBaseJavaModule(reactContext) {

    companion object {
        /** How long an explicit capture waits for MainActivity to get focus. */
        private const val FOCUS_WAIT_MS = 10_000L
    }

    private var clipboardManager: ClipboardManager =
        reactContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    private var listener: ClipboardManager.OnPrimaryClipChangedListener? = null
    private var isListening = false
    private var lastEmittedTime: Long = 0 // for clipboard listener debounce
    private val debounceTime: Long = 0 // milliseconds (increase to debounce clipboard listener)

    override fun getName(): String {
        return "ClipboardListener"
    }

    @ReactMethod
    fun startListening() {
        if (isListening) {
            return
        }

        // Existing clipboard content is a baseline, not a fresh copy. On newer
        // Android versions background access may be denied; the foreground
        // share activity also records a baseline when a share is accepted.
        try {
            ClipboardObservations.baseline(clipboardManager.primaryClip, reactApplicationContext.contentResolver)
        } catch (_: SecurityException) {}

        // Clipboard listener (primary-clip changes only)
        listener = ClipboardManager.OnPrimaryClipChangedListener {
            try {
                ClipboardObservations.observe(clipboardManager.primaryClip, reactApplicationContext.contentResolver)
                    ?.let {
                        if (!it.isEcho) PendingShares.clear()
                        sendEventToJS(it.toMap())
                    }
            } catch (e: Exception) {
                android.util.Log.e("ClipCascade", "Failed to read clipboard", e)
            }
        }
        clipboardManager.addPrimaryClipChangedListener(listener)
        isListening = true
    }

    @ReactMethod
    fun stopListening(promise: Promise) {
        try {
            stopClipboardListener()
            promise.resolve(null)
        } catch (error: Exception) {
            promise.reject("CLIPBOARD_STOP_FAILED", "Clipboard monitoring could not finish stopping", error)
        }
    }

    private fun stopClipboardListener() {
        listener?.let {
            clipboardManager.removePrimaryClipChangedListener(it)
            listener = null
            isListening = false
        }
    }

    /**
     * Explicit one-shot capture (tile / notification action / UI button).
     *
     * The tile and the notification action ask for it while MainActivity is
     * still coming to the front. Android refuses a clipboard read until the
     * window has focus, so the read waits for it (see WindowFocus).
     */
    @ReactMethod
    fun captureNow() {
        WindowFocus.whenFocused(FOCUS_WAIT_MS) {
            reactApplicationContext.runOnNativeModulesQueueThread { capture() }
        }
    }

    private fun capture() {
        try {
            ClipboardObservations.capture(clipboardManager.primaryClip, reactApplicationContext.contentResolver)
                ?.let {
                    if (!it.isEcho) PendingShares.clear()
                    sendEventToJS(it.toMap(), force = true)
                }
        } catch (e: Exception) {
            android.util.Log.e("ClipCascade", "Failed to capture clipboard", e)
        }
    }

    private fun sendEventToJS(params: WritableMap, force: Boolean = false) {
        val currentTime = System.currentTimeMillis()
        if (force || currentTime - lastEmittedTime > debounceTime) {
            lastEmittedTime = currentTime
            reactApplicationContext
                .getJSModule(DeviceEventManagerModule.RCTDeviceEventEmitter::class.java)
                .emit("onClipboardChange", params)
        }
    }

    @ReactMethod
    fun addListener(type: String?) {
        // Required for RN built-in Event Emitter Calls.
    }

    @ReactMethod
    fun removeListeners(type: Int?) {
        // Required for RN built-in Event Emitter Calls.
    }
}
