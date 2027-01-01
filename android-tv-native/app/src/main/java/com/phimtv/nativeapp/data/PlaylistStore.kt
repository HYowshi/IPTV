package com.phimtv.nativeapp.data

import android.content.Context
import android.net.Uri
import android.util.AtomicFile
import java.io.InputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Call from a worker. Imports are private copies, so a USB drive can be removed later. */
class PlaylistStore(private val context: Context, private val sources: List<String> = DEFAULT_SOURCES) {
    private val imported = AtomicFile(java.io.File(context.filesDir, "imported.m3u"))
    // A separate cache forces one curated fetch after upgrading from the legacy merged feed.
    // Keep the old cache readable until then so an offline upgrade still has channels.
    private val remote = AtomicFile(java.io.File(context.filesDir, "remote-catalog-v2.m3u"))
    private val legacyRemote = AtomicFile(java.io.File(context.filesDir, "remote-catalog.m3u"))
    fun load(): List<Channel> = synchronized(storageLock) {
        // openRead also recovers AtomicFile backups after an interrupted write on older Android.
        val saved = runCatching { imported.openRead().use { parse(it) } }.getOrNull()
        if (!saved.isNullOrEmpty()) return@synchronized saved
        val cached = runCatching { remote.openRead().use { parse(it) } }.getOrNull()
        if (!cached.isNullOrEmpty()) return@synchronized cached
        val legacy = runCatching { legacyRemote.openRead().use { parse(it) } }.getOrNull()
        if (!legacy.isNullOrEmpty()) return@synchronized legacy
        context.assets.open("channels.m3u").use { parse(it) }
    }
    /** Downloads catalog text only. A partial refresh never replaces a complete cache. */
    fun refresh(): List<Channel> {
        require(sources.isNotEmpty()) { "No catalog sources" }
        val entries = sources.flatMap { source ->
            val url = URL(source)
            require(url.protocol == "http" || url.protocol == "https") { "Invalid catalog source" }
            val connection = url.openConnection() as HttpURLConnection
            connection.connectTimeout = 10_000
            connection.readTimeout = 10_000
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("User-Agent", "PhimTVCatalog/0.1")
            try {
                if (connection.responseCode != HttpURLConnection.HTTP_OK) throw IOException("Catalog unavailable")
                require(connection.contentLengthLong <= MAX_BYTES) { "Catalog exceeds size limit" }
                val text = connection.inputStream.use { readBounded(it).toString(Charsets.UTF_8) }
                M3uParser.parse(text, source).also { require(it.isNotEmpty()) { "Empty catalog source" } }
            } finally {
                connection.disconnect()
            }
        }
        // Serialize parsed metadata rather than retaining unneeded provider directives.
        // EXTGRP preserves quotes in group names without inventing M3U escaping.
        val text = buildString {
            appendLine("#EXTM3U")
            for (entry in entries) {
                append("#EXTINF:-1")
                entry.logoUrl?.let { append(" tvg-logo=\"").append(it).append('"') }
                append(',').appendLine(entry.name)
                append("#EXTGRP:").appendLine(entry.group)
                for ((name, value) in entry.headers) append("#EXTVLCOPT:http-").append(name.lowercase()).append('=').appendLine(value)
                if (entry.unsupportedReason != null) appendLine("#EXTDRM:unsupported")
                appendLine(entry.streamUrl)
            }
        }
        val bytes = text.toByteArray(Charsets.UTF_8)
        require(bytes.size <= MAX_BYTES) { "Merged catalog exceeds size limit" }
        val merged = M3uParser.parse(text)
        require(merged.isNotEmpty()) { "Empty merged catalog" }
        synchronized(storageLock) {
            if (Thread.currentThread().isInterrupted) throw IOException("Catalog operation cancelled")
            val output = remote.startWrite()
            try {
                output.write(bytes)
                remote.finishWrite(output)
            } catch (error: Exception) {
                remote.failWrite(output)
                throw error
            }
        }
        return importedChannels().ifEmpty { merged }
    }
    fun isRefreshDue(nowMillis: Long = System.currentTimeMillis()): Boolean = synchronized(storageLock) {
        if (hasImportedPlaylist()) return@synchronized false
        val savedAt = lastSuccessfulUpdateMillis() ?: return@synchronized true
        nowMillis < savedAt || nowMillis - savedAt >= REFRESH_INTERVAL_MS
    }
    /** Last complete curated metadata refresh, or null before a valid curated cache exists. */
    fun lastSuccessfulUpdateMillis(): Long? = synchronized(storageLock) {
        val cached = runCatching { remote.openRead().use { parse(it) } }.getOrNull()
        if (cached.isNullOrEmpty()) null else remote.baseFile.lastModified().takeIf { it > 0 }
    }
    fun hasImportedPlaylist(): Boolean = importedChannels().isNotEmpty()
    private fun importedChannels() = synchronized(storageLock) {
        runCatching { imported.openRead().use { parse(it) } }.getOrDefault(emptyList())
    }
    fun import(uri: Uri): List<Channel> {
        require(uri.scheme == "content") { "Select a document" }
        val bytes = requireNotNull(context.contentResolver.openInputStream(uri)).use { readBounded(it) }
        val result = M3uParser.parse(bytes.toString(Charsets.UTF_8))
        require(result.isNotEmpty()) { "Empty playlist" }
        synchronized(storageLock) {
            if (Thread.currentThread().isInterrupted) throw IOException("Catalog operation cancelled")
            val output = imported.startWrite()
            try {
                output.write(bytes)
                imported.finishWrite(output)
            } catch (error: Exception) {
                imported.failWrite(output)
                throw error
            }
        }
        return result
    }
    fun restore(): List<Channel> = synchronized(storageLock) {
        imported.delete()
        load()
    }
    private fun parse(input: InputStream) = M3uParser.parse(readBounded(input).toString(Charsets.UTF_8))
    private fun readBounded(input: InputStream): ByteArray {
        val output = java.io.ByteArrayOutputStream()
        val buffer = ByteArray(8192)
        var count: Int
        while (input.read(buffer).also { count = it } != -1) {
            if (Thread.currentThread().isInterrupted) throw IOException("Catalog operation cancelled")
            require(output.size() + count <= MAX_BYTES) { "Playlist exceeds 4 MB" }
            output.write(buffer, 0, count)
        }
        return output.toByteArray()
    }
    companion object {
        // Activities share the same private files during a configuration change.
        // AtomicFile needs external synchronization, including openRead recovery.
        private val storageLock = Any()
        private const val MAX_BYTES = 4 * 1024 * 1024
        const val REFRESH_INTERVAL_MS = 24 * 60 * 60 * 1000L
        private val DEFAULT_SOURCES = listOf(
            "https://raw.githubusercontent.com/HYowshi/IPTV/main/app_channels.m3u",
        )
    }
}
