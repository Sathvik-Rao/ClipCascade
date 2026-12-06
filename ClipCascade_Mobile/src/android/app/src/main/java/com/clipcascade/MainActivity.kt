// android\app\src\main\java\com\clipcascade\MainActivity.kt
package com.clipcascade

import android.content.Intent
import android.content.Context
import android.os.Bundle
import com.facebook.react.ReactActivity
import com.facebook.react.modules.core.DeviceEventManagerModule
import com.facebook.react.ReactActivityDelegate
import com.facebook.react.ReactInstanceManager
import com.facebook.react.devsupport.interfaces.DevSupportManager
import com.facebook.react.defaults.DefaultReactActivityDelegate
import com.facebook.react.defaults.DefaultNewArchitectureEntryPoint.fabricEnabled
import androidx.work.WorkManager
import androidx.work.PeriodicWorkRequestBuilder
import java.util.concurrent.TimeUnit
import androidx.work.ExistingPeriodicWorkPolicy
import android.util.Log


class MainActivity : ReactActivity() {
    companion object {
        const val TAG = "ClipCascade"
        const val WORK_NAME = "schedule_work"

        fun scheduleJob(context: Context) {
            val request = PeriodicWorkRequestBuilder<ScheduleService>(15, TimeUnit.MINUTES)
                .addTag(WORK_NAME)
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                WORK_NAME, ExistingPeriodicWorkPolicy.KEEP, request
            )
        }
    }

    /**
    * Returns the name of the main component registered from JavaScript. This is used to schedule
    * rendering of the component.
    */
    override fun getMainComponentName(): String = "ClipCascade"

    /**
    * Returns the instance of the [ReactActivityDelegate]. We use [DefaultReactActivityDelegate]
    * which allows you to enable New Architecture with a single boolean flags [fabricEnabled]
    */
    override fun createReactActivityDelegate(): ReactActivityDelegate =
      DefaultReactActivityDelegate(this, mainComponentName, fabricEnabled)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        intent?.let {
            if (savedInstanceState == null) handleIntent(it) else clearShareIntent(it)
        }

        try{
            val bridgeData = AsyncStorageBridge(applicationContext)
            val enablePeriodicChecks = bridgeData.getValue("enable_periodic_checks")?.toBoolean() ?: true
            if(enablePeriodicChecks) {
                scheduleJob(applicationContext)
            } else {
                WorkManager.getInstance(applicationContext).cancelAllWorkByTag(WORK_NAME)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error scheduling job", e)
        }
    }

    override fun onStart() {
        super.onStart()
        ScheduleService.onActivityStarted(applicationContext)
    }

    override fun onStop() {
        ScheduleService.onActivityStopped()
        super.onStop()
    }

    override fun onPause() {
        super.onPause()
        val rm: ReactInstanceManager = reactNativeHost.reactInstanceManager
        val dsm: DevSupportManager = rm.devSupportManager
        if (dsm.devSupportEnabled) {
          dsm.hideRedboxDialog()
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        WindowFocus.changed(hasFocus)
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        setIntent(intent)
        intent?.let { handleIntent(it) }
    }

    private fun handleIntent(intent: Intent) {
        // Android may restore the task's original share intent from Recents,
        // even after the activity's own intent has been consumed.
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) {
            clearShareIntent(intent)
            // A tile tap asks for one capture. Reopening the task it started
            // from Recents hands the same intent back, and acting on it again
            // would read and send the clipboard without the user asking.
            if (ClipboardTileService.ACTION_CAPTURE_CLIPBOARD == intent.action) {
                intent.action = Intent.ACTION_MAIN
            }
        }
        ClipboardContent.fromIntent(intent, contentResolver)?.let { content ->
            // A delayed clipboard reread must not supersede this explicit
            // share merely because the clipboard still contains older text.
            val baseline = try {
                val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
                ClipboardObservations.beginShare(clipboard.primaryClip, contentResolver)
            } catch (_: SecurityException) {
                ClipboardObservations.beginShare(null, contentResolver)
            }
            PendingShares.add(content, baseline)
            // Buffer first, then consume before notifying JavaScript. Keep URI
            // grant flags so the buffered attachments remain readable.
            clearShareIntent(intent)
            try {
                reactInstanceManager.currentReactContext
                    ?.getJSModule(DeviceEventManagerModule.RCTDeviceEventEmitter::class.java)
                    ?.emit("SHARE_AVAILABLE", null)
            } catch (e: Exception) {
                // The startup slot remains available if React is not ready yet.
                Log.d(TAG, "Share buffered until JavaScript initializes", e)
            }
        }

        // Internal actions below. This activity is exported (LAUNCHER + share
        // target), and an exported activity accepts any explicit intent no
        // matter what its intent-filters say, so require proof the intent came
        // from us. Without this, any installed app could start MainActivity
        // with ACTION_CAPTURE_CLIPBOARD and have ClipCascade read the clipboard
        // and transmit it on demand.
        val isInternalAction =
            "com.clipcascade.NOTIFICATION_ACTION" == intent.action ||
                ClipboardTileService.ACTION_CAPTURE_CLIPBOARD == intent.action
        if (isInternalAction && !InternalIntents.isInternal(applicationContext, intent)) {
            Log.w(TAG, "Ignoring internal action from an external caller: ${intent.action}")
            return
        }

        // custom notification action
        if ("com.clipcascade.NOTIFICATION_ACTION" == intent.action) {
            val action = intent.getStringExtra("action")
            if (action == "foreground_service_stopped_running") {
                try {
                    AsyncStorageBridge(applicationContext)
                        .setValue("foreground_service_stopped_running", "true")
                } catch (e: Exception) {
                    Log.e(TAG, "Error connecting/initializing values to AsyncStorageBridge", e)
                }
            }
        }

        // Quick Settings tile / explicit capture intent
        if (ClipboardTileService.ACTION_CAPTURE_CLIPBOARD == intent.action) {
            // Buffer first: on a cold start there is no React context to
            // receive the event, and the sync service may not be connected.
            // JavaScript collects the request when it can send.
            PendingCapture.request()
            try {
                reactInstanceManager.currentReactContext
                    ?.getJSModule(DeviceEventManagerModule.RCTDeviceEventEmitter::class.java)
                    ?.emit("CAPTURE_CLIPBOARD_NOW", null)
            } catch (e: Exception) {
                Log.d(TAG, "Clipboard capture buffered until JavaScript initializes", e)
            }
            // Consumed, like a share: this intent must not ask a second time.
            intent.action = Intent.ACTION_MAIN
        }
    }

    private fun clearShareIntent(intent: Intent) {
        if (intent.action != Intent.ACTION_SEND &&
            intent.action != Intent.ACTION_SEND_MULTIPLE &&
            intent.action != Intent.ACTION_PROCESS_TEXT) return

        intent.action = Intent.ACTION_MAIN
        intent.removeExtra(Intent.EXTRA_STREAM)
        intent.removeExtra(Intent.EXTRA_TEXT)
        intent.removeExtra(Intent.EXTRA_HTML_TEXT)
        intent.removeExtra(Intent.EXTRA_PROCESS_TEXT)
        intent.clipData = null
        intent.type = null
        setIntent(intent)
    }

}
