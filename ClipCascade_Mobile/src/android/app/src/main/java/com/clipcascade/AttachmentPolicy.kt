package com.clipcascade

import android.content.ContentResolver
import android.net.Uri

/** Which attachment URIs ClipCascade reads, and which received file names it saves. */
internal object AttachmentPolicy {
    /**
     * Attachments are read with this app's privileges. A file:// URI, or a
     * content URI served by one of this app's own providers, would let another
     * app (through a share intent or the clipboard) make ClipCascade send its
     * private files. Only content URIs from other apps' providers are read;
     * those open only when their owner granted access.
     */
    fun isReadableAttachment(uri: Uri): Boolean {
        if (uri.scheme != ContentResolver.SCHEME_CONTENT) return false
        // The resolver ignores a "userId@" prefix when it looks up the provider.
        val authority = uri.authority?.substringAfterLast('@')?.lowercase()
        if (authority.isNullOrEmpty()) return false
        val own = BuildConfig.APPLICATION_ID.lowercase()
        return authority != own && !authority.startsWith("$own.")
    }

    fun requireReadableAttachment(uri: Uri) {
        require(isReadableAttachment(uri)) { "Unsupported attachment URI" }
    }

    /** Received names become file names in the download folder; mirrors FileTransfer.js. */
    fun isSafeFileName(name: String): Boolean =
        name.isNotEmpty() && name.length <= 255 && name != "." && name != ".." &&
            name.none { it == '/' || it == '\\' || it.isISOControl() }
}
