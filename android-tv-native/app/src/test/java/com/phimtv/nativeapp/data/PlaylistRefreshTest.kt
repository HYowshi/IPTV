package com.phimtv.nativeapp.data

import android.content.Context
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import java.io.Closeable
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28])
class PlaylistRefreshTest {
    private lateinit var context: Context
    private var server: MetadataServer? = null

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        clearSavedCatalogs()
    }

    @After
    fun tearDown() {
        server?.close()
        clearSavedCatalogs()
    }

    @Test
    fun loadUsesTheSavedRemoteCatalogBeforeTheBundle() {
        File(context.filesDir, "remote-catalog-v2.m3u").writeText(playlist("Fresh catalog"))

        assertEquals(listOf("Fresh catalog"), PlaylistStore(context).load().map { it.name })
    }

    @Test
    fun restoreRemovesTheImportAndRevealsTheRemoteCatalog() {
        File(context.filesDir, "imported.m3u").writeText(playlist("Imported"))
        File(context.filesDir, "remote-catalog-v2.m3u").writeText(playlist("Fresh catalog"))
        val store = PlaylistStore(context)
        assertEquals(listOf("Imported"), store.load().map { it.name })

        assertEquals(listOf("Fresh catalog"), store.restore().map { it.name })
        assertTrue(File(context.filesDir, "remote-catalog-v2.m3u").isFile)
    }

    @Test
    fun validImportStillTakesPriorityOverTheRemoteCatalog() {
        File(context.filesDir, "imported.m3u").writeText(playlist("Imported"))
        File(context.filesDir, "remote-catalog-v2.m3u").writeText(playlist("Remote"))

        assertEquals(listOf("Imported"), PlaylistStore(context).load().map { it.name })
    }

    @Test
    fun emptyRemoteCatalogFallsBackToTheBundle() {
        File(context.filesDir, "remote-catalog-v2.m3u").writeText("#EXTM3U\n# no channels\n")

        val names = PlaylistStore(context).load().map { it.name }

        assertTrue(names.isNotEmpty())
        assertFalse(names.contains("Fresh catalog"))
    }

    @Test
    fun loadRecoversTheRemoteAtomicFileBackup() {
        val backup = File(context.filesDir, "remote-catalog-v2.m3u.bak")
        backup.writeText(playlist("Recovered remote"))

        assertEquals(listOf("Recovered remote"), PlaylistStore(context).load().map { it.name })
        assertTrue(File(context.filesDir, "remote-catalog-v2.m3u").isFile)
    }

    @Test
    fun loadAndFreshnessChecksNeverDownload() {
        val local = startServer()
        val store = localStore(local)

        assertTrue(store.load().isNotEmpty())
        assertTrue(store.isRefreshDue())
        assertFalse(store.hasImportedPlaylist())
        assertTrue(local.requests.isEmpty())
    }

    @Test
    fun refreshMergesBothSourcesAndCachesOnlyTheirMetadata() {
        val local = startServer()
        local.respond("/first.m3u", """
            #EXTM3U
            #EXTINF:-1 tvg-logo="/logo.png" group-title="News",First
            #EXTVLCOPT:http-user-agent=Local TV
            /media/first.m3u8|Referer=http%3A%2F%2Fexample.invalid%2Fpage
        """.trimIndent())
        local.respond("/second.m3u", playlist("Second"))
        val store = localStore(local)

        val refreshed = store.refresh()

        assertEquals(listOf("First", "Second"), refreshed.map { it.name })
        assertEquals("News", refreshed.first().group)
        assertEquals(local.baseUrl + "/logo.png", refreshed.first().logoUrl)
        assertEquals(local.baseUrl + "/media/first.m3u8", refreshed.first().streamUrl)
        assertEquals(mapOf("User-Agent" to "Local TV", "Referer" to "http://example.invalid/page"), refreshed.first().headers)
        assertEquals(refreshed, PlaylistStore(context).load())
        assertFalse(store.isRefreshDue())
        assertEquals(listOf("/first.m3u", "/second.m3u"), local.requests.toList())
    }

    @Test
    fun failedSecondSourceRetainsThePreviousCompleteCatalog() {
        val local = startServer()
        local.respond("/first.m3u", playlist("First"))
        local.respond("/second.m3u", playlist("Second"))
        val store = localStore(local)
        store.refresh()
        val cache = File(context.filesDir, "remote-catalog-v2.m3u")
        val saved = cache.readBytes()
        val savedTime = cache.lastModified()
        local.respond("/first.m3u", playlist("Replacement"))
        local.respond("/second.m3u", "unavailable", status = 503)

        assertTrue(runCatching { store.refresh() }.isFailure)

        assertTrue(saved.contentEquals(cache.readBytes()))
        assertEquals(savedTime, cache.lastModified())
        assertEquals(listOf("First", "Second"), store.load().map { it.name })
    }

    @Test
    fun emptySecondSourceDoesNotReplaceTheSavedCatalog() {
        val local = startServer()
        local.respond("/first.m3u", playlist("Replacement"))
        local.respond("/second.m3u", "#EXTM3U\n# no valid entries\n")
        val cache = File(context.filesDir, "remote-catalog-v2.m3u")
        cache.writeText(playlist("Saved"))
        val saved = cache.readBytes()

        assertTrue(runCatching { localStore(local).refresh() }.isFailure)

        assertTrue(saved.contentEquals(cache.readBytes()))
        assertEquals(listOf("Saved"), PlaylistStore(context).load().map { it.name })
    }

    @Test
    fun refreshRejectsRedirectsWithoutFollowingThem() {
        val local = startServer()
        local.respond("/first.m3u", playlist("First"))
        local.respond("/second.m3u", "", status = 302, location = local.baseUrl + "/redirected.m3u")
        local.respond("/redirected.m3u", playlist("Redirected"))

        assertTrue(runCatching { localStore(local).refresh() }.isFailure)

        assertEquals(listOf("/first.m3u", "/second.m3u"), local.requests.toList())
        assertFalse(File(context.filesDir, "remote-catalog-v2.m3u").exists())
    }

    @Test
    fun oversizedSourceWithoutAContentLengthIsRejectedWithoutReplacingTheCache() {
        val local = startServer()
        val oversized = playlist("Too large") + "#".repeat(4 * 1024 * 1024)
        local.respond("/first.m3u", oversized, includeLength = false)
        local.respond("/second.m3u", playlist("Second"))
        val cache = File(context.filesDir, "remote-catalog-v2.m3u")
        cache.writeText(playlist("Saved"))
        val saved = cache.readBytes()

        assertTrue(runCatching { localStore(local).refresh() }.isFailure)

        assertTrue(saved.contentEquals(cache.readBytes()))
        assertEquals(listOf("/first.m3u"), local.requests.toList())
    }

    @Test
    fun oversizedMergedCacheIsRejectedWithoutReplacingTheCache() {
        val local = startServer()
        fun largePlaylist(prefix: String) = buildString {
            append("#EXTM3U\n")
            repeat(36) { index ->
                append("#EXTINF:-1,$prefix$index" + "x".repeat(60_000) + "\n")
                append("https://example.invalid/$prefix/$index\n")
            }
        }
        local.respond("/first.m3u", largePlaylist("A"))
        local.respond("/second.m3u", largePlaylist("B"))
        val cache = File(context.filesDir, "remote-catalog-v2.m3u")
        cache.writeText(playlist("Saved"))
        val saved = cache.readBytes()

        assertTrue(runCatching { localStore(local).refresh() }.isFailure)

        assertTrue(saved.contentEquals(cache.readBytes()))
        assertEquals(listOf("/first.m3u", "/second.m3u"), local.requests.toList())
    }

    @Test
    fun refreshPreservesTheActiveImportAndRestoreUsesTheNewRemoteCache() {
        val local = startServer()
        local.respond("/first.m3u", playlist("First"))
        local.respond("/second.m3u", playlist("Second"))
        val imported = File(context.filesDir, "imported.m3u")
        imported.writeText(playlist("Imported"))
        val saved = imported.readBytes()
        val store = localStore(local)

        assertEquals(listOf("Imported"), store.refresh().map { it.name })

        assertTrue(saved.contentEquals(imported.readBytes()))
        assertTrue(store.hasImportedPlaylist())
        assertFalse(store.isRefreshDue(Long.MAX_VALUE))
        assertEquals(listOf("First", "Second"), store.restore().map { it.name })
        assertFalse(store.hasImportedPlaylist())
    }

    @Test
    fun cacheExpiresAtOneDayAndAnEmptyImportDoesNotSuppressRefresh() {
        val cache = File(context.filesDir, "remote-catalog-v2.m3u")
        cache.writeText(playlist("Cached"))
        val writtenAt = cache.lastModified()
        File(context.filesDir, "imported.m3u").writeText("#EXTM3U\n")
        val store = PlaylistStore(context)

        assertFalse(store.hasImportedPlaylist())
        assertFalse(store.isRefreshDue(writtenAt + DAY_MS - 1))
        assertTrue(store.isRefreshDue(writtenAt + DAY_MS))
    }

    @Test
    fun missingOrEmptyRemoteCatalogIsDueForRefresh() {
        val store = PlaylistStore(context)
        assertTrue(store.isRefreshDue(0))
        File(context.filesDir, "remote-catalog-v2.m3u").writeText("#EXTM3U\n")

        assertTrue(store.isRefreshDue(0))
    }

    @Test
    fun validImportedBackupSuppressesRefresh() {
        File(context.filesDir, "imported.m3u.bak").writeText(playlist("Recovered import"))
        val store = PlaylistStore(context)

        assertTrue(store.hasImportedPlaylist())
        assertFalse(store.isRefreshDue(Long.MAX_VALUE))
    }

    @Test
    fun legacyCatalogRemainsAvailableOfflineButDoesNotDelayTheCuratedFetch() {
        File(context.filesDir, "remote-catalog.m3u").writeText(playlist("Legacy saved"))
        val store = PlaylistStore(context)

        assertEquals(listOf("Legacy saved"), store.load().map { it.name })
        assertTrue(store.isRefreshDue())
        assertNull(store.lastSuccessfulUpdateMillis())
    }

    @Test
    fun successfulRefreshTimeComesFromTheValidCuratedCacheAndSurvivesAStoreRecreation() {
        val local = startServer()
        local.respond("/first.m3u", playlist("First"))
        local.respond("/second.m3u", playlist("Second"))
        val store = localStore(local)
        assertNull(store.lastSuccessfulUpdateMillis())
        val before = System.currentTimeMillis()

        store.refresh()

        val savedAt = requireNotNull(store.lastSuccessfulUpdateMillis())
        assertTrue(savedAt in before..System.currentTimeMillis())
        assertEquals(savedAt, PlaylistStore(context).lastSuccessfulUpdateMillis())
        assertFalse(store.isRefreshDue(savedAt + DAY_MS - 1))
        assertTrue(store.isRefreshDue(savedAt + DAY_MS))
        local.respond("/second.m3u", "offline", status = 503)
        assertTrue(runCatching { store.refresh() }.isFailure)
        assertEquals(savedAt, store.lastSuccessfulUpdateMillis())
    }

    @Test
    fun invalidCuratedCacheHasNoSuccessfulUpdateTimeAndUsesTheLegacyFallback() {
        File(context.filesDir, "remote-catalog-v2.m3u").writeText("#EXTM3U\n")
        File(context.filesDir, "remote-catalog.m3u").writeText(playlist("Legacy saved"))
        val store = PlaylistStore(context)

        assertNull(store.lastSuccessfulUpdateMillis())
        assertTrue(store.isRefreshDue())
        assertEquals(listOf("Legacy saved"), store.load().map { it.name })
    }

    @Test
    fun cachedProtectionMarkersDiscardPayloadsAndRetainEachSourcesScope() {
        val local = startServer()
        local.respond("/first.m3u", """
            #EXTM3U
            #EXTINF:-1,Before manifest key
            https://example.invalid/before
            #EXT-X-KEY:synthetic-hls-secret
            #EXTINF:-1,After manifest key
            https://example.invalid/after
        """.trimIndent())
        local.respond("/second.m3u", """
            #EXTM3U
            #EXTINF:-1 license_key="synthetic-attribute-secret",Attribute protected
            https://example.invalid/attribute
            #EXTINF:-1,Kodi protected
            #KODIPROP:inputstream.adaptive.license_key=synthetic-kodi-secret
            https://example.invalid/kodi
            #EXTINF:-1,VLC protected
            #EXTVLCOPT:drm-license-url=synthetic-vlc-secret
            https://example.invalid/vlc
            #EXTINF:-1,Clear
            https://example.invalid/clear
        """.trimIndent())
        val refreshed = localStore(local).refresh()
        val cachedText = File(context.filesDir, "remote-catalog-v2.m3u").readText()

        assertEquals(6, refreshed.size)
        assertTrue(refreshed.take(5).all { it.unsupportedReason != null })
        assertEquals(null, refreshed.last().unsupportedReason)
        assertTrue(cachedText.contains("#EXTDRM:unsupported"))
        assertFalse(cachedText.contains("synthetic-"))
        assertFalse(cachedText.contains("license_key"))
        assertEquals(refreshed, PlaylistStore(context).load())
        assertEquals(listOf("/first.m3u", "/second.m3u"), local.requests.toList())
    }

    @Test
    fun duplicateFromAnotherSourceCannotRemoveAProtectionWarning() {
        val local = startServer()
        local.respond("/first.m3u", playlist("Same"))
        local.respond("/second.m3u", "#EXTINF:-1,Same\n#EXTDRM:synthetic-secret\nhttps://example.invalid/live.m3u8\n")

        val refreshed = localStore(local).refresh()

        assertEquals(1, refreshed.size)
        assertNotNull(refreshed.single().unsupportedReason)
        assertEquals(refreshed, PlaylistStore(context).load())
    }

    private fun startServer() = MetadataServer().also { server = it }

    private fun localStore(local: MetadataServer) = PlaylistStore(
        context,
        listOf(local.baseUrl + "/first.m3u", local.baseUrl + "/second.m3u"),
    )

    private fun playlist(name: String) = "#EXTM3U\n#EXTINF:-1,$name\nhttps://example.invalid/live.m3u8\n"

    private fun clearSavedCatalogs() {
        for (name in listOf("imported.m3u", "remote-catalog.m3u", "remote-catalog-v2.m3u")) {
            for (suffix in listOf("", ".bak", ".new")) File(context.filesDir, name + suffix).delete()
        }
    }

    companion object {
        private const val DAY_MS = 24 * 60 * 60 * 1000L
    }

    /** Local HTTP metadata fixture; it never serves or requests provider content. */
    private class MetadataServer : Closeable {
        private data class Response(
            val body: ByteArray,
            val status: Int,
            val location: String?,
            val includeLength: Boolean,
        )

        private val socket = ServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
        private val responses = ConcurrentHashMap<String, Response>()
        val requests = CopyOnWriteArrayList<String>()
        val baseUrl = "http://127.0.0.1:${socket.localPort}"
        private val worker = Thread({
            while (!socket.isClosed) {
                try {
                    socket.accept().use { client ->
                        client.soTimeout = 2_000
                        val reader = client.getInputStream().bufferedReader(Charsets.US_ASCII)
                        val request = reader.readLine() ?: return@use
                        val path = request.split(' ').getOrNull(1) ?: return@use
                        while (!reader.readLine().isNullOrEmpty()) Unit
                        requests.add(path)
                        val response = responses[path] ?: Response(ByteArray(0), 404, null, true)
                        val headers = buildString {
                            append("HTTP/1.1 ${response.status} Synthetic\r\n")
                            append("Content-Type: application/x-mpegURL\r\n")
                            if (response.includeLength) append("Content-Length: ${response.body.size}\r\n")
                            response.location?.let { append("Location: $it\r\n") }
                            append("Connection: close\r\n\r\n")
                        }
                        client.getOutputStream().apply {
                            write(headers.toByteArray(Charsets.US_ASCII))
                            write(response.body)
                            flush()
                        }
                    }
                } catch (_: SocketException) {
                    // Expected when an oversized response is rejected or the fixture closes.
                } catch (_: IOException) {
                    // A rejected response may close the connection before all bytes are sent.
                }
            }
        }, "playlist-metadata-fixture").apply { isDaemon = true; start() }

        fun respond(path: String, body: String, status: Int = 200, location: String? = null, includeLength: Boolean = true) {
            responses[path] = Response(body.toByteArray(Charsets.UTF_8), status, location, includeLength)
        }

        override fun close() {
            socket.close()
            worker.join(2_000)
        }
    }
}
