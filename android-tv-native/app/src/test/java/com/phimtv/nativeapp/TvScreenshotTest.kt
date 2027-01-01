package com.phimtv.nativeapp

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Rect
import android.os.Looper
import android.util.AtomicFile
import android.view.View
import android.widget.EditText
import android.widget.TextView
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.PlayerView
import androidx.recyclerview.widget.RecyclerView
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.LooperMode
import java.io.File

/** Real activity chrome rendered by native Android graphics, with no media or logo requests. */
@UnstableApi
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28], qualifiers = "w960dp-h540dp-land-xhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@LooperMode(LooperMode.Mode.PAUSED)
class TvScreenshotTest {
    private var controller: ActivityController<MainActivity>? = null

    @Before
    fun seedOfflineCatalog() {
        RuntimeEnvironment.setFontScale(1f)
        val context = RuntimeEnvironment.getApplication()
        // An imported catalog prevents automatic refresh. Omitting tvg-logo prevents
        // LogoLoader from opening connections, and no channel is selected for playback.
        val imported = AtomicFile(File(context.filesDir, "imported.m3u"))
        imported.delete()
        val output = imported.startWrite()
        try {
            output.write(FIXTURE.toByteArray(Charsets.UTF_8))
            imported.finishWrite(output)
        } catch (error: Exception) {
            imported.failWrite(output)
            throw error
        }
    }

    @After
    fun tearDown() {
        controller?.pause()?.stop()?.destroy()
        controller = null
        AtomicFile(File(RuntimeEnvironment.getApplication().filesDir, "imported.m3u")).delete()
        shadowOf(Looper.getMainLooper()).idle()
        RuntimeEnvironment.setFontScale(1f)
    }

    @Test
    fun tv1080() {
        val activity = launch(1920, 1080)
        focusFirstChannel(activity, 1920, 1080)
        capture(activity, "tv-1080.png", 1920, 1080)
    }

    @Test
    @Config(qualifiers = "w960dp-h540dp-land-tvdpi")
    fun tv720() {
        // Android's TV density is 213 dpi; explicit output dimensions avoid the
        // 1278 x 719 rounding that 960 x 540 dp otherwise produces.
        val activity = launch(1280, 720)
        focusFirstChannel(activity, 1280, 720)
        capture(activity, "tv-720.png", 1280, 720)
    }

    @Test
    fun tv1080LargeText() {
        RuntimeEnvironment.setFontScale(1.3f)
        val activity = launch(1920, 1080)
        focusFirstChannel(activity, 1920, 1080)
        assertEquals(1.3f, activity.resources.configuration.fontScale, 0.01f)
        capture(activity, "tv-1080-font130.png", 1920, 1080)
    }

    @Test
    fun tv1080EmptySearch() {
        val activity = launch(1920, 1080)
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        val search = activity.findViewById<EditText>(R.id.search)
        search.setText("__NO_CHANNEL_MATCH__")
        await { list.adapter?.itemCount == 0 }
        measureAndLayout(activity, 1920, 1080)
        assertTrue("Search must retain a usable focus target when there are no channels", search.requestFocus())
        assertTrue(search.hasFocus())
        assertInsideViewport(search, 1920, 1080)
        assertNoPlayback(activity)
        capture(activity, "tv-empty.png", 1920, 1080)
    }

    @Test
    fun tv1080Watch() {
        captureWatch("tv-watch.png")
    }

    @Test
    fun tv1080WatchLargeText() {
        RuntimeEnvironment.setFontScale(1.3f)
        captureWatch("tv-watch-font130.png")
    }

    private fun captureWatch(name: String) {
        val activity = launch(1920, 1080)
        // Switching layout modes without selecting a channel keeps all media I/O off.
        MainActivity::class.java.getDeclaredMethod("setBrowsing", Boolean::class.javaPrimitiveType)
            .apply { isAccessible = true }.invoke(activity, false)
        measureAndLayout(activity, 1920, 1080)
        focusFirstChannel(activity, 1920, 1080, browsing = false)
        capture(activity, name, 1920, 1080)
    }

    private fun launch(width: Int, height: Int): MainActivity {
        val created = Robolectric.buildActivity(MainActivity::class.java)
            .setup().visible().windowFocusChanged(true)
        controller = created
        val activity = created.get()
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        await { list.adapter?.itemCount == CHANNELS.size }
        measureAndLayout(activity, width, height)
        assertNoPlayback(activity)
        return activity
    }

    private fun focusFirstChannel(activity: MainActivity, width: Int, height: Int, browsing: Boolean = true) {
        val list = activity.findViewById<RecyclerView>(R.id.channels)
        list.scrollToPosition(0)
        measureAndLayout(activity, width, height)
        await { list.findViewHolderForAdapterPosition(0) != null }
        val row = requireNotNull(list.findViewHolderForAdapterPosition(0)).itemView
        assertTrue("The first channel must accept remote focus", row.requestFocus())
        assertTrue(row.hasFocus())
        assertInsideViewport(row, width, height)
        assertTextFits(row.findViewById(R.id.channel_name), width, height)
        assertTextFits(row.findViewById(R.id.channel_group), width, height)
        assertTrue("A channel row must provide at least a 48dp focus target", row.height >= (48 * activity.resources.displayMetrics.density).toInt())
        listOf(R.id.library_title, R.id.channel_count).forEach { id ->
            assertTextFits(activity.findViewById(id), width, height)
        }
        val visibleControls = listOf(R.id.refresh_playlist, R.id.search, R.id.group_filter, R.id.browse_home,
            R.id.browse_options, R.id.favorite_filter) +
            if (browsing) listOf(R.id.browse_watch) else listOf(R.id.fullscreen, R.id.options)
        visibleControls.forEach { id ->
            val control = activity.findViewById<View>(id)
            assertTrue("Visible control $id must be focusable", control.isFocusable)
            assertInsideViewport(control, width, height)
        }
        val options = activity.findViewById<View>(if (browsing) R.id.browse_options else R.id.options)
        options.performClick()
        measureAndLayout(activity, width, height)
        listOf(R.id.import_playlist, R.id.restore, R.id.source_type, R.id.quality).forEach { id ->
            val control = activity.findViewById<View>(id)
            assertTrue("Advanced control $id must be focusable", control.isFocusable)
            assertInsideViewport(control, width, height)
        }
        options.performClick()
        measureAndLayout(activity, width, height)
        // The optional tray changes available height; resolve the current holder again.
        assertTrue(requireNotNull(list.findViewHolderForAdapterPosition(0)).itemView.requestFocus())
        assertNoPlayback(activity)
    }

    private fun assertInsideViewport(view: View, width: Int, height: Int) {
        assertTrue("Focus target must be visible", view.isShown)
        assertTrue("Focus target must have a nonzero size", view.width > 0 && view.height > 0)
        val position = IntArray(2)
        view.getLocationInWindow(position)
        assertTrue("Focus target must start inside the viewport", position[0] >= 0 && position[1] >= 0)
        assertTrue("Focus target must end inside the viewport", position[0] + view.width <= width && position[1] + view.height <= height)
        val visible = Rect()
        assertTrue("Focus target must have visible bounds", view.getGlobalVisibleRect(visible))
        assertEquals("Focus target must not be clipped horizontally by its ancestors", view.width, visible.width())
        assertEquals("Focus target must not be clipped vertically by its ancestors", view.height, visible.height())
    }

    private fun assertTextFits(view: TextView, width: Int, height: Int) {
        assertInsideViewport(view, width, height)
        val textLayout = requireNotNull(view.layout) { "Text must have been laid out" }
        val availableHeight = view.height - view.compoundPaddingTop - view.compoundPaddingBottom
        if (textLayout.lineCount > 0) {
            assertTrue("Text must not be vertically clipped",
                textLayout.getLineBottom(textLayout.lineCount - 1) <= availableHeight)
        }
    }

    private fun assertNoPlayback(activity: MainActivity) {
        val player = activity.findViewById<PlayerView>(R.id.player_view)
        assertNull("Screenshot fixtures must never create a player or request media", player.player)
        assertFalse("Screenshot fixtures must not keep the display awake", player.keepScreenOn)
    }

    private fun measureAndLayout(activity: MainActivity, width: Int, height: Int) {
        val decor = activity.window.decorView
        repeat(2) {
            decor.measure(
                View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(height, View.MeasureSpec.EXACTLY),
            )
            decor.layout(0, 0, width, height)
            shadowOf(Looper.getMainLooper()).idle()
        }
    }

    private fun capture(activity: MainActivity, name: String, width: Int, height: Int) {
        measureAndLayout(activity, width, height)
        val configured = System.getenv("PHIMTV_SCREENSHOT_DIR")?.takeIf { it.isNotBlank() }
            ?: System.getProperty("phimtv.screenshotDir")?.takeIf { it.isNotBlank() }
        val sourceRoot = File(requireNotNull(System.getProperty("phimtv.playlistSourceRoot")))
        val directory = configured?.let(::File)
            ?: File(sourceRoot, "android-tv-native/.impeccable/review")
        assertTrue("Could not create screenshot output directory", directory.isDirectory || directory.mkdirs())
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        try {
            activity.window.decorView.draw(Canvas(bitmap))
            File(directory, name).outputStream().use { stream ->
                assertTrue("PNG compression failed", bitmap.compress(Bitmap.CompressFormat.PNG, 100, stream))
            }
        } finally {
            bitmap.recycle()
        }
    }

    private fun await(condition: () -> Boolean) {
        val deadline = System.nanoTime() + 10_000_000_000L
        while (!condition() && System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        shadowOf(Looper.getMainLooper()).idle()
        assertTrue("Timed out waiting for the local UI fixture", condition())
    }

    private companion object {
        val CHANNELS = listOf(
            "VTV1 HD" to "Truyền hình Việt Nam",
            "VTV2 HD" to "Truyền hình Việt Nam",
            "VTV3 HD" to "Truyền hình Việt Nam",
            "VTV4 HD" to "Truyền hình Việt Nam",
            "VTV5 HD" to "Truyền hình Việt Nam",
            "VTV Cần Thơ" to "Truyền hình Việt Nam",
            "HTV7 HD" to "Giải trí tổng hợp",
            "HTV9 HD" to "Giải trí tổng hợp",
            "THVL1 HD" to "Giải trí tổng hợp",
            "THVL2 HD" to "Giải trí tổng hợp",
            "VTC1 HD" to "Tin tức & cuộc sống",
            "VTC3 HD" to "Thể thao",
            "Hà Nội 1" to "Địa phương",
            "Hà Nội 2" to "Địa phương",
            "Đà Nẵng TV" to "Địa phương",
            "Bình Dương TV" to "Địa phương",
        )
        val FIXTURE = buildString {
            appendLine("#EXTM3U")
            CHANNELS.forEachIndexed { index, (name, group) ->
                appendLine("#EXTINF:-1 group-title=\"$group\",$name")
                appendLine("https://example.invalid/channel-$index.m3u8")
            }
        }
    }
}
