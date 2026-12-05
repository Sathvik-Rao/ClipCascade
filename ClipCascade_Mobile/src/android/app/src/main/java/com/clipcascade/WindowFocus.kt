package com.clipcascade

import android.os.SystemClock

/**
 * Whether MainActivity has input focus, and one action waiting for it.
 *
 * Since Android 10 an app may read the clipboard only while one of its windows
 * has input focus. The Quick Settings tile and the notification's "Share
 * clipboard now" action both bring MainActivity to the front, and the capture
 * they ask for used to run a moment before the window got focus: Android
 * refused the read, and the tap shared nothing. A capture now waits here until
 * the window has focus, for a few seconds at most.
 */
object WindowFocus {
    private var focused = false
    private var waiting: (() -> Unit)? = null
    private var waitingUntil = 0L

    /** Called by MainActivity whenever its window gains or loses focus. */
    fun changed(hasFocus: Boolean) {
        val action = synchronized(this) {
            focused = hasFocus
            val pending = waiting
            if (!hasFocus || pending == null) return
            waiting = null
            if (SystemClock.elapsedRealtime() > waitingUntil) return
            pending
        }
        action()
    }

    /**
     * Runs [action] now if the window has focus. Otherwise it runs once the
     * window gets focus within [timeoutMs], and not at all after that. Only
     * one action waits; a newer one replaces it.
     */
    fun whenFocused(timeoutMs: Long, action: () -> Unit) {
        synchronized(this) {
            if (!focused) {
                waiting = action
                waitingUntil = SystemClock.elapsedRealtime() + timeoutMs
                return
            }
        }
        action()
    }
}
