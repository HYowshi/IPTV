package com.phimtv.nativeapp

import android.os.Looper
import android.widget.EditText
import androidx.media3.common.util.UnstableApi
import androidx.recyclerview.widget.RecyclerView
import com.phimtv.nativeapp.data.PlaylistStore
import com.phimtv.nativeapp.data.M3uParser
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.LooperMode
import java.io.File

@UnstableApi
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28], qualifiers = "w960dp-h540dp-land")
@LooperMode(LooperMode.Mode.PAUSED)
class NativeScreenTest {
    private var controller: ActivityController<MainActivity>? = null

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        File(RuntimeEnvironment.getApplication().filesDir, "imported.m3u").delete()
        File(RuntimeEnvironment.getApplication().filesDir, "imported.m3u.bak").delete()
        shadowOf(Looper.getMainLooper()).idle()
    }

    @Test
    fun opensBundledPlaylistWithoutStartingPlaybackAndHasLocalIcons() {
        val activity = launch()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        await { (list.adapter?.itemCount ?: 0) > 0 }
        assertTrue("Bundled curated catalog must be usable offline", list.adapter!!.itemCount > 0)
        val player = activity.findViewById<androidx.media3.ui.PlayerView>(R.id.player_view)
        assertNull("Opening the app must not auto-play a channel", player.player)
        assertNotNull(activity.getDrawable(R.drawable.ic_channel))
        assertNotNull(activity.getDrawable(R.drawable.tv_banner))
        assertNotNull(activity.getDrawable(R.mipmap.ic_launcher))
    }

    @Test
    fun bundledCatalogMatchesTheCuratedGithubFeed() {
        val sourceRoot = File(requireNotNull(System.getProperty("phimtv.playlistSourceRoot")))
        val expected = listOf("app_channels.m3u")
            .flatMap { M3uParser.parse(File(sourceRoot, it).readText(Charsets.UTF_8)) }
            .map { it.id }.toSet()
        val actual = PlaylistStore(RuntimeEnvironment.getApplication()).load().map { it.id }.toSet()
        assertTrue("Curated catalog must not be empty", expected.isNotEmpty())
        // IDs keep provider URLs and any query tokens out of assertion output.
        assertEquals("Bundled catalog differs from the published app feed", expected, actual)
    }

    @Test
    fun backClearsEmptySearchThenCanReturnToRowsAndExit() {
        val activity = launch()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        val search = activity.findViewById<EditText>(R.id.search)
        await { (list.adapter?.itemCount ?: 0) > 0 }
        search.requestFocus()
        search.setText("__NO_MATCHING_CHANNEL_638__")
        await { list.adapter!!.itemCount == 0 }

        activity.onBackPressedDispatcher.onBackPressed()
        assertEquals("", search.text.toString())
        await { list.adapter!!.itemCount > 0 }
        // Back can return focus to rows first; another Back must be able to finish.
        repeat(3) {
            if (!activity.isFinishing) {
                activity.onBackPressedDispatcher.onBackPressed()
                shadowOf(Looper.getMainLooper()).idle()
                activity.window.decorView.measure(
                    android.view.View.MeasureSpec.makeMeasureSpec(1920, android.view.View.MeasureSpec.EXACTLY),
                    android.view.View.MeasureSpec.makeMeasureSpec(1080, android.view.View.MeasureSpec.EXACTLY),
                )
                activity.window.decorView.layout(0, 0, 1920, 1080)
                shadowOf(Looper.getMainLooper()).idle()
            }
        }
        assertTrue("Back should not trap the user in an empty search", activity.isFinishing)
    }

    @Test
    fun recoversImportedAtomicFileBackupAfterInterruptedWrite() {
        val context = RuntimeEnvironment.getApplication()
        val base = File(context.filesDir, "imported.m3u")
        base.delete()
        File(base.path + ".bak").writeText("#EXTM3U\n#EXTINF:-1,Recovered\nhttps://example.invalid/live.m3u8")
        val loaded = PlaylistStore(context).load()
        assertEquals(listOf("Recovered"), loaded.map { it.name })
        assertTrue(base.isFile)
    }

    @Test
    fun fullscreenHidesChromeAndBackRestoresChannelList() {
        val activity = launch()
        val sidebar = activity.findViewById<android.view.View>(R.id.sidebar)
        activity.findViewById<android.view.View>(R.id.fullscreen).performClick()
        assertEquals(android.view.View.GONE, sidebar.visibility)
        assertEquals(android.view.View.GONE, activity.findViewById<android.view.View>(R.id.playback_controls).visibility)
        assertEquals(0, activity.findViewById<android.view.View>(R.id.root).paddingLeft)
        activity.onBackPressedDispatcher.onBackPressed()
        assertEquals(android.view.View.VISIBLE, sidebar.visibility)
        assertEquals(android.view.View.VISIBLE, activity.findViewById<android.view.View>(R.id.playback_controls).visibility)
        assertFalse(activity.isFinishing)
    }

    private fun launch(): MainActivity {
        val created = Robolectric.buildActivity(MainActivity::class.java).setup().visible()
        controller = created
        return created.get()
    }

    private fun await(condition: () -> Boolean) {
        val deadline = System.nanoTime() + 10_000_000_000L
        while (!condition() && System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        shadowOf(Looper.getMainLooper()).idle()
        assertTrue("Timed out waiting for UI worker", condition())
    }
}
