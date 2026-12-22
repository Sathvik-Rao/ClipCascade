package com.clipcascade

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import android.webkit.CookieManager
import com.facebook.react.modules.network.CookieJarContainer
import com.facebook.react.modules.network.OkHttpClientProvider
import java.io.File
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * The session cookies shared by fetch and both WebSocket modes.
 *
 * React Native keeps cookies in WebView's CookieManager by default, which loads WebView into
 * the process. Android kills every process that has WebView loaded whenever WebView is
 * updated, and that silently stopped sync. This jar stores them in app-private preferences.
 * Like CookieManager, it keeps session cookies across process restarts.
 */
internal object AppCookieJar : CookieJarContainer {
    private const val TAG = "AppCookieJar"
    private const val PREFERENCES = "session_cookies"
    private const val WEBVIEW_IMPORT_DONE = "webview_import_done"

    private lateinit var preferences: SharedPreferences
    private val cookies = LinkedHashMap<String, Cookie>()
    // True after an update from a version that used CookieManager, until its session is moved here.
    private var importPending = false

    fun install(context: Context) {
        preferences = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        // Each entry is "origin URL\nSet-Cookie value"; the URL restores host-only cookies.
        preferences.all.values.filterIsInstance<String>().forEach { entry ->
            val url = entry.substringBefore('\n').toHttpUrlOrNull() ?: return@forEach
            Cookie.parse(url, entry.substringAfter('\n'))?.let { cookies[key(it)] = it }
        }
        // Nothing has loaded WebView this early, so its leftover files can be deleted safely.
        val webViewData = File(context.dataDir, "app_webview")
        if (preferences.getBoolean(WEBVIEW_IMPORT_DONE, false)) webViewData.deleteRecursively()
        importPending = webViewData.exists()
        OkHttpClientProvider.setOkHttpClientFactory {
            OkHttpClientProvider.createClientBuilder(context).cookieJar(this).build()
        }
    }

    @Synchronized override fun loadForRequest(url: HttpUrl): List<Cookie> {
        if (importPending) importFromWebView(url)
        val now = System.currentTimeMillis()
        return cookies.values.filter { it.expiresAt > now && it.matches(url) }
    }

    @Synchronized override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        val now = System.currentTimeMillis()
        val editor = preferences.edit()
        cookies.forEach { cookie ->
            val key = key(cookie)
            if (cookie.expiresAt > now) {
                this.cookies[key] = cookie
                editor.putString(key, "$url\n$cookie")
            } else {
                this.cookies.remove(key)
                editor.remove(key)
            }
        }
        editor.apply()
    }

    @Synchronized fun clear() {
        cookies.clear()
        importPending = false
        check(preferences.edit().clear().putBoolean(WEBVIEW_IMPORT_DONE, true).commit()) {
            "Could not clear saved cookies"
        }
    }

    // Keeps users logged in across the update. Loads WebView one last time, in this process only.
    private fun importFromWebView(url: HttpUrl) {
        try {
            val header = CookieManager.getInstance().getCookie(url.toString()) ?: return
            val imported = header.split("; ").filter { '=' in it }.map { pair ->
                Cookie.Builder().name(pair.substringBefore('=')).value(pair.substringAfter('='))
                    .hostOnlyDomain(url.host).apply { if (url.isHttps) secure() }.build()
            }
            saveFromResponse(url, imported)
            preferences.edit().putBoolean(WEBVIEW_IMPORT_DONE, true).apply()
        } catch (e: Exception) {
            Log.w(TAG, "Could not import the previous session; log in again", e)
        }
        importPending = false
    }

    // React Native would install its CookieManager-backed jar here.
    override fun setCookieJar(cookieJar: CookieJar) {}

    override fun removeCookieJar() {}

    private fun key(cookie: Cookie) = "${cookie.domain}|${cookie.path}|${cookie.name}"
}
