package com.phimtv.nativeapp

import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Looper
import android.util.AtomicFile
import android.view.View
import android.widget.TextView
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.mediacodec.MediaCodecUtil
import androidx.media3.ui.PlayerView
import androidx.recyclerview.widget.RecyclerView
import com.phimtv.nativeapp.data.M3uParser
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.LooperMode
import org.robolectric.shadows.MediaCodecInfoBuilder
import org.robolectric.shadows.MediaCodecInfoBuilder.CodecCapabilitiesBuilder
import org.robolectric.shadows.ShadowMediaCodecList
import java.io.Closeable
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketException
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Exercises MainActivity -> row selection -> its real ExoPlayer/HTTP/HLS pipeline.
 * Fixtures contain only generated black frames and no audio. The master omits
 * CODECS so the HLS extractor must read a segment to discover the tracks. Robolectric supplies
 * Android shadows, so these tests cannot establish hardware decoding or rendering.
 */
@UnstableApi
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28], qualifiers = "w960dp-h540dp-land")
@LooperMode(LooperMode.Mode.PAUSED)
class PlaybackIntegrationTest {
    private var controller: ActivityController<MainActivity>? = null
    private var server: SyntheticHlsServer? = null

    @Before
    fun advertiseShadowAvcDecoder() {
        // The default Robolectric codec list is empty. Advertise AVC so the
        // production track selector requests the fixture's video segments.
        // MediaCodec itself is still a shadow; this does not decode the video.
        val profile = MediaCodecInfo.CodecProfileLevel().apply {
            this.profile = MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline
            level = MediaCodecInfo.CodecProfileLevel.AVCLevel3
        }
        val capabilities = CodecCapabilitiesBuilder.newBuilder()
            .setMediaFormat(MediaFormat.createVideoFormat("video/avc", 160, 90))
            .setProfileLevels(arrayOf(profile))
            .setColorFormats(intArrayOf(MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface))
            .build()
        ShadowMediaCodecList.addCodec(
            MediaCodecInfoBuilder.newBuilder()
                .setName("OMX.android.h264.decoder")
                .setIsEncoder(false)
                .setCapabilities(capabilities)
                .build(),
        )
        MediaCodecUtil.clearDecoderInfoCache()
    }

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        server?.close()
        val imported = File(RuntimeEnvironment.getApplication().filesDir, "imported.m3u")
        AtomicFile(imported).delete()
        shadowOf(Looper.getMainLooper()).idle()
    }

    @Test
    fun rowClickStartsActualHlsSourceAndLoadsSyntheticMedia() {
        exerciseActualPlayer("/master.m3u8")
    }

    @Test
    fun autoModeLoadsExtensionlessHlsAfterActualRowClick() {
        exerciseActualPlayer("/live")
    }

    @Test
    fun returningHomeKeepsPlaybackStoppedAcrossLifecycleUntilTheChannelIsSelectedAgain() {
        val local = SyntheticHlsServer().also { server = it }
        writeImportedPlaylist(local.baseUrl + "/master.m3u8")
        val created = Robolectric.buildActivity(MainActivity::class.java).setup().visible()
        controller = created
        val activity = created.get()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        val playerView = activity.findViewById<PlayerView>(R.id.player_view)
        await("imported synthetic channel") { list.adapter?.itemCount == 1 }
        layout(activity.window.decorView)
        await("bound synthetic channel") { list.findViewHolderForAdapterPosition(0) != null }
        assertTrue(list.findViewHolderForAdapterPosition(0)!!.itemView.performClick())
        val initialPlayer = playerView.player
        assertNotNull("Selecting the channel must start the actual player", initialPlayer)
        await("selected channel manifest request") { local.requests.any { it.path == "/master.m3u8" } }

        assertTrue(activity.findViewById<View>(R.id.browse_home).performClick())

        assertNull("Returning Home must detach the player", playerView.player)
        assertEquals(View.VISIBLE, activity.findViewById<View>(R.id.browse_hero).visibility)
        assertEquals(View.GONE, activity.findViewById<View>(R.id.viewing_area).visibility)
        created.pause().stop()
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(100))
        assertNull("Backgrounding Home must not restore playback", playerView.player)
        created.start()
        assertNull("onStart must respect Home even when a channel was selected earlier", playerView.player)
        created.resume().visible()
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(100))
        assertNull("Resuming Home must wait for an explicit channel selection", playerView.player)

        layout(activity.window.decorView)
        await("channel tile after lifecycle restart") { list.findViewHolderForAdapterPosition(0) != null }
        assertTrue(list.findViewHolderForAdapterPosition(0)!!.itemView.performClick())

        val restartedPlayer = playerView.player
        assertNotNull("Selecting the channel again must restore playback", restartedPlayer)
        assertNotSame("The released player must be replaced", initialPlayer, restartedPlayer)
        assertEquals(local.baseUrl + "/master.m3u8", restartedPlayer!!.currentMediaItem?.localConfiguration?.uri.toString())
        assertTrue(restartedPlayer.playWhenReady)
        assertEquals(View.GONE, activity.findViewById<View>(R.id.browse_hero).visibility)
        assertEquals(View.VISIBLE, activity.findViewById<View>(R.id.viewing_area).visibility)
    }

    @Test
    fun reportsHttpStatusWithoutShowingPrivateUrlOrServerBody() {
        val local = SyntheticHlsServer().also { server = it }
        writeImportedPlaylist(local.baseUrl + "/forbidden.m3u8?private=DO_NOT_DISPLAY_QUERY")
        val created = Robolectric.buildActivity(MainActivity::class.java).setup().visible()
        controller = created
        val activity = created.get()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        await("synthetic forbidden row") { list.adapter?.itemCount == 1 }
        layout(activity.window.decorView)
        await("bound forbidden row") { list.findViewHolderForAdapterPosition(0) != null }
        list.findViewHolderForAdapterPosition(0)!!.itemView.performClick()
        val selectedPlayer = activity.findViewById<PlayerView>(R.id.player_view).player
        val status = activity.findViewById<TextView>(R.id.player_status)
        await("HTTP failure in the actual player") { activity.findViewById<View>(R.id.retry).visibility == View.VISIBLE }
        val message = status.text.toString()
        assertTrue("HTTP status is needed to distinguish an expired source from a decoder failure", message.contains("HTTP 403"))
        assertFalse(message.contains("DO_NOT_DISPLAY"))
        assertFalse(message.contains(local.baseUrl))
        assertSame("An access denial must not replace the selected player's format", selectedPlayer, activity.findViewById<PlayerView>(R.id.player_view).player)
        assertTrue("Only the selected forbidden source may be requested", local.requests.all { it.path == "/forbidden.m3u8" })
    }

    @Test
    fun refreshedAddressReplacesTheFailedSelectedSource() {
        val local = SyntheticHlsServer().also { server = it }
        writeImportedPlaylist(local.baseUrl + "/forbidden.m3u8")
        val created = Robolectric.buildActivity(MainActivity::class.java).setup().visible()
        controller = created
        val activity = created.get()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        await("synthetic row") { list.adapter?.itemCount == 1 }
        layout(activity.window.decorView)
        await("bound row") { list.findViewHolderForAdapterPosition(0) != null }
        list.findViewHolderForAdapterPosition(0)!!.itemView.performClick()
        await("failed source") { activity.findViewById<View>(R.id.retry).visibility == View.VISIBLE }

        val updated = M3uParser.parse("#EXTINF:-1 group-title=\"Synthetic\",Synthetic local channel\n" + local.baseUrl + "/master.m3u8")
        // Deliver the catalog result at the same boundary as background refresh.
        MainActivity::class.java.getDeclaredMethod("showPlaylist", List::class.java).apply { isAccessible = true }.invoke(activity, updated)
        await("replacement HLS request") { local.requests.any { it.path == "/clip000.ts" } }
        val current = activity.findViewById<PlayerView>(R.id.player_view).player!!
        assertEquals(local.baseUrl + "/master.m3u8", current.currentMediaItem!!.localConfiguration!!.uri.toString())
    }

    private fun exerciseActualPlayer(path: String) {
        val local = SyntheticHlsServer().also { server = it }
        writeImportedPlaylist(local.baseUrl + path)
        val created = Robolectric.buildActivity(MainActivity::class.java).setup().visible()
        controller = created
        val activity = created.get()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        val playerView = activity.findViewById<PlayerView>(R.id.player_view)
        await("imported synthetic row") { list.adapter?.itemCount == 1 }
        layout(activity.window.decorView)
        await("bound synthetic row") { list.findViewHolderForAdapterPosition(0) != null }
        assertNull("Opening an imported playlist must not prepare a player", playerView.player)
        assertTrue("Opening a playlist must not fetch media", local.requests.isEmpty())

        assertTrue(list.findViewHolderForAdapterPosition(0)!!.itemView.performClick())
        val player = playerView.player as? ExoPlayer
        assertNotNull("Clicking the actual channel row must create ExoPlayer", player)
        player!!
        assertEquals(local.baseUrl + path, player.currentMediaItem?.localConfiguration?.uri.toString())
        assertTrue("A channel click must request playback", player.playWhenReady)
        assertEquals("Synthetic local channel", activity.findViewById<TextView>(R.id.now_playing).text.toString())
        assertEquals(View.GONE, activity.findViewById<View>(R.id.player_hint).visibility)

        await("HLS segment request (player state=${player.playbackState})") {
            local.requests.any { it.path == "/clip000.ts" } || activity.findViewById<View>(R.id.retry).visibility == View.VISIBLE
        }
        // Auto mode can replace a progressive source after its format mismatch.
        // Observe the player bound by the activity after that asynchronous retry.
        val preparedPlayer = playerView.player as ExoPlayer
        assertNull("Synthetic HLS preparation error: ${preparedPlayer.playerError?.errorCodeName}", preparedPlayer.playerError)
        assertTrue("The production HTTP data source must request the selected channel", local.requests.any { it.path == path })
        assertTrue("The production HLS source must resolve the variant playlist", local.requests.any { it.path == "/video.m3u8" })
        assertTrue("The production HLS extractor must receive generated transport-stream bytes", local.requests.any { it.path == "/clip000.ts" })
        assertTrue("The imported user agent must reach manifest and segment requests", local.requests.all { it.headers["user-agent"] == "PhimTVSyntheticIntegration/1" })
        await("published HLS timeline and tracks") {
            (!preparedPlayer.currentTimeline.isEmpty && !preparedPlayer.currentTracks.isEmpty) || preparedPlayer.playerError != null
        }
        assertNull("Synthetic HLS preparation error: ${preparedPlayer.playerError?.errorCodeName}", preparedPlayer.playerError)
        assertFalse("The actual source must publish a timeline", preparedPlayer.currentTimeline.isEmpty)
        assertFalse("The actual source must publish tracks", preparedPlayer.currentTracks.isEmpty)
    }

    private fun writeImportedPlaylist(url: String) {
        val file = AtomicFile(File(RuntimeEnvironment.getApplication().filesDir, "imported.m3u"))
        val output = file.startWrite()
        try {
            output.write("#EXTM3U\n#EXTINF:-1 group-title=\"Synthetic\",Synthetic local channel\n#EXTVLCOPT:http-user-agent=PhimTVSyntheticIntegration/1\n$url\n".toByteArray())
            file.finishWrite(output)
        } catch (error: Exception) {
            file.failWrite(output)
            throw error
        }
    }

    private fun layout(view: View) {
        view.measure(
            View.MeasureSpec.makeMeasureSpec(1920, View.MeasureSpec.EXACTLY),
            View.MeasureSpec.makeMeasureSpec(1080, View.MeasureSpec.EXACTLY),
        )
        view.layout(0, 0, 1920, 1080)
        shadowOf(Looper.getMainLooper()).idle()
    }

    private fun await(description: String, condition: () -> Boolean) {
        val deadline = System.nanoTime() + 15_000_000_000L
        while (!condition() && System.nanoTime() < deadline) {
            // PAUSED mode runs the player's background looper, but its shared
            // Android clock is frozen. ExoPlayer's delayed loading work needs
            // virtual time to advance as well as the real socket thread to run.
            shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(10))
            Thread.sleep(10)
        }
        shadowOf(Looper.getMainLooper()).idle()
        if (!condition()) {
            val player = controller?.get()?.findViewById<PlayerView>(R.id.player_view)?.player as? ExoPlayer
            val playbackThread = player?.playbackLooper?.thread
            fail(
                "Timed out waiting for $description; requests=${server?.requests?.map { it.path }}; " +
                    "state=${player?.playbackState}; error=${player?.playerError?.errorCodeName}; " +
                    "playbackThreadAlive=${playbackThread?.isAlive}; " +
                    "playbackStack=${playbackThread?.stackTrace?.joinToString(" -> ")}",
            )
        }
    }

    private data class Request(val path: String, val headers: Map<String, String>)

    /** Deliberately serves only local test resources; no proxy or outbound client. */
    private class SyntheticHlsServer : Closeable {
        private val socket = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
        val baseUrl = "http://127.0.0.1:${socket.localPort}"
        val requests = CopyOnWriteArrayList<Request>()
        private val thread = Thread({
            while (!socket.isClosed) {
                try {
                    socket.accept().use { client ->
                        client.soTimeout = 5_000
                        val input = client.getInputStream().bufferedReader(Charsets.US_ASCII)
                        val first = input.readLine() ?: return@use
                        val path = first.split(' ').getOrNull(1)?.substringBefore('?') ?: "/"
                        val headers = linkedMapOf<String, String>()
                        while (true) {
                            val line = input.readLine() ?: break
                            if (line.isEmpty()) break
                            if (':' in line) headers[line.substringBefore(':').lowercase()] = line.substringAfter(':').trim()
                        }
                        requests.add(Request(path, headers))
                        val resource = when (path) {
                            "/live", "/master.m3u8" -> "master.m3u8"
                            "/video.m3u8", "/clip000.ts", "/clip001.ts", "/clip002.ts" -> path.drop(1)
                            else -> null
                        }
                        val bytes = resource?.let {
                            javaClass.getResourceAsStream("/synthetic-hls/$it")?.use { stream -> stream.readBytes() }
                        }
                        val forbidden = path == "/forbidden.m3u8"
                        val body = if (forbidden) "DO_NOT_DISPLAY_SERVER_BODY".toByteArray() else bytes ?: ByteArray(0)
                        val status = if (forbidden) "403 Forbidden" else if (bytes == null) "404 Not Found" else "200 OK"
                        val type = if (path.endsWith(".ts")) "video/mp2t" else "application/vnd.apple.mpegurl"
                        client.getOutputStream().apply {
                            write("HTTP/1.1 $status\r\nContent-Type: $type\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray(Charsets.US_ASCII))
                            write(body)
                            flush()
                        }
                    }
                } catch (error: SocketException) {
                    if (!socket.isClosed) throw error
                }
            }
        }, "synthetic-hls-loopback").apply { isDaemon = true; start() }

        override fun close() {
            socket.close()
            thread.join(5_000)
        }
    }
}
