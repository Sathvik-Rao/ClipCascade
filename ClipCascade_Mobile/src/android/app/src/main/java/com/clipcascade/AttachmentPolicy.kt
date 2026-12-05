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

    private const val FORBIDDEN_NAME_CHARACTERS = "/\\:*?\"<>|"

    // Bidirectional controls can disguise a name's real extension.
    private fun isBidiControl(c: Char): Boolean =
        c == '\u061C' || c == '\u200E' || c == '\u200F' ||
            c in '\u202A'..'\u202E' || c in '\u2066'..'\u2069'

    /**
     * Whether a name may be created in the download folder as it stands.
     *
     * JavaScript makes received names safe before saving (ReceivedFiles.js);
     * this is the last check before a file is created and accepts exactly what
     * that step produces. The length limit is in UTF-8 bytes, which is what
     * file systems count: 255 UTF-16 units of a multi-byte script is too long
     * to create.
     */
    fun isSafeFileName(name: String): Boolean =
        name.isNotEmpty() && name != "." && name != ".." &&
            name.toByteArray(Charsets.UTF_8).size <= 255 &&
            !name.startsWith(' ') && !name.endsWith(' ') && !name.endsWith('.') &&
            name.none {
                it in FORBIDDEN_NAME_CHARACTERS || it < '\u0020' || it in '\u007F'..'\u009F' || isBidiControl(it)
            } &&
            !hasLoneSurrogate(name)

    private fun hasLoneSurrogate(name: String): Boolean {
        var index = 0
        while (index < name.length) {
            val current = name[index]
            if (current.isHighSurrogate() && index + 1 < name.length && name[index + 1].isLowSurrogate()) {
                index += 2
            } else if (current.isSurrogate()) {
                return true
            } else {
                index++
            }
        }
        return false
    }
}
