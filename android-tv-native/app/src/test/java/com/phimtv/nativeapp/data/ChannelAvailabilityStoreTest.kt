package com.phimtv.nativeapp.data

import android.content.Context
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28])
class ChannelAvailabilityStoreTest {
    private lateinit var context: Context
    private val first = channel("First", "https://example.invalid/first?token=synthetic")
    private val second = channel("Second", "https://example.invalid/second")
    private val now = 1_800_000_000_000L

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        clearState()
    }

    @After
    fun tearDown() = clearState()

    @Test
    fun decisiveFailureImmediatelyHidesOnlyThatEndpointAndPersists() {
        val store = ChannelAvailabilityStore(context)

        assertTrue(store.recordFailure(first, decisive = true, nowMillis = now))

        assertEquals(listOf(second), store.visibleChannels(listOf(first, second), now + 1))
        assertEquals(1, store.quarantinedCount(listOf(first, second), now + 1))
        assertTrue(ChannelAvailabilityStore(context).isQuarantined(first, now + 1))
        assertFalse(ChannelAvailabilityStore(context).isQuarantined(second, now + 1))
        val persisted = File(context.filesDir, "channel-availability-v1.bin").readBytes().toString(Charsets.ISO_8859_1)
        assertFalse(persisted.contains("example.invalid"))
        assertFalse(persisted.contains("synthetic"))
    }

    @Test
    fun threeTransientFailuresWithinOneDayHideTheEndpointForSixHours() {
        val store = ChannelAvailabilityStore(context)
        assertFalse(store.recordFailure(first, nowMillis = now))
        assertFalse(store.recordFailure(first, nowMillis = now + 1_000))
        assertTrue(store.recordFailure(first, nowMillis = now + 2_000))

        assertTrue(store.isQuarantined(first, now + 2_000 + SIX_HOURS_MS - 1))
        assertFalse(store.isQuarantined(first, now + 2_000 + SIX_HOURS_MS))
        assertEquals(listOf(first, second), store.visibleChannels(listOf(first, second), now + DAY_MS))
    }

    @Test
    fun transientHistoryPersistsAcrossStoreRecreationButASeparateEndpointIsUnaffected() {
        assertFalse(ChannelAvailabilityStore(context).recordFailure(first, nowMillis = now))
        assertFalse(ChannelAvailabilityStore(context).recordFailure(first, nowMillis = now + 1))

        assertTrue(ChannelAvailabilityStore(context).recordFailure(first, nowMillis = now + 2))
        assertFalse(ChannelAvailabilityStore(context).recordFailure(second, nowMillis = now + 3))
        assertTrue(ChannelAvailabilityStore(context).isQuarantined(first, now + 4))
        assertFalse(ChannelAvailabilityStore(context).isQuarantined(second, now + 4))
    }

    @Test
    fun transientFailuresOutsideTheWindowDoNotAccumulate() {
        val store = ChannelAvailabilityStore(context)
        assertFalse(store.recordFailure(first, nowMillis = now))
        assertFalse(store.recordFailure(first, nowMillis = now + 1))

        assertFalse(store.recordFailure(first, nowMillis = now + DAY_MS))
        assertFalse(store.isQuarantined(first, now + DAY_MS))
    }

    @Test
    fun decisiveQuarantineExpiresAfterOneDayAndARetryStartsANewFailureWindow() {
        val store = ChannelAvailabilityStore(context)
        store.recordFailure(first, decisive = true, nowMillis = now)

        assertTrue(store.isQuarantined(first, now + DAY_MS - 1))
        assertFalse(store.isQuarantined(first, now + DAY_MS))
        assertFalse(store.recordFailure(first, nowMillis = now + DAY_MS))
        assertFalse(store.recordFailure(first, nowMillis = now + DAY_MS + 1))
        assertTrue(store.recordFailure(first, nowMillis = now + DAY_MS + 2))
    }

    @Test
    fun playbackSuccessClearsBothQuarantineAndTransientHistory() {
        val store = ChannelAvailabilityStore(context)
        store.recordFailure(first, decisive = true, nowMillis = now)

        assertTrue(store.recordSuccess(first))
        assertFalse(ChannelAvailabilityStore(context).isQuarantined(first, now + 1))
        assertFalse(store.recordFailure(first, nowMillis = now + 2))
        assertFalse(store.recordFailure(first, nowMillis = now + 3))
        assertFalse(store.isQuarantined(first, now + 3))
    }

    @Test
    fun replacementUrlsOrHeadersAreEligibleImmediatelyWhileMetadataChangesRetainTheEndpointState() {
        val store = ChannelAvailabilityStore(context)
        store.recordFailure(first, decisive = true, nowMillis = now)

        assertFalse(store.isQuarantined(first.copy(streamUrl = first.streamUrl + "&v=2"), now + 1))
        assertFalse(store.isQuarantined(first.copy(headers = mapOf("Referer" to "https://example.invalid/new")), now + 1))
        assertTrue(store.isQuarantined(first.copy(id = "new-id", name = "Renamed", group = "Updated"), now + 1))
    }

    @Test
    fun headerOrderAndCaseDoNotChangeTheEndpointFingerprint() {
        val store = ChannelAvailabilityStore(context)
        val original = first.copy(headers = linkedMapOf("User-Agent" to "Synthetic TV", "Referer" to "https://example.invalid/"))
        val reordered = first.copy(headers = linkedMapOf("referer" to "https://example.invalid/", "user-agent" to "Synthetic TV"))
        store.recordFailure(original, decisive = true, nowMillis = now)

        assertTrue(store.isQuarantined(reordered, now + 1))
    }

    @Test
    fun aBackwardClockDoesNotHideTheEndpointIndefinitely() {
        val store = ChannelAvailabilityStore(context)
        store.recordFailure(first, decisive = true, nowMillis = now)

        assertFalse(store.isQuarantined(first, now - DAY_MS))
        assertFalse(store.recordFailure(first, nowMillis = now - DAY_MS))
        assertFalse(store.isQuarantined(first, now - DAY_MS))
    }

    @Test
    fun corruptStateFailsOpenWithoutChangingThePlaylist() {
        val playlistFile = File(context.filesDir, "imported.m3u")
        val playlist = "#EXTM3U\n#EXTINF:-1,Imported\nhttps://example.invalid/imported\n"
        playlistFile.writeText(playlist)
        File(context.filesDir, "channel-availability-v1.bin").writeText("truncated state")

        assertEquals(listOf(first, second), ChannelAvailabilityStore(context).visibleChannels(listOf(first, second), now))
        assertEquals(playlist, playlistFile.readText())
        playlistFile.delete()
    }

    @Test
    fun availabilityStateRecoversTheAtomicBackup() {
        ChannelAvailabilityStore(context).recordFailure(first, decisive = true, nowMillis = now)
        val file = File(context.filesDir, "channel-availability-v1.bin")
        assertTrue(file.renameTo(File(context.filesDir, "channel-availability-v1.bin.bak")))

        assertTrue(ChannelAvailabilityStore(context).isQuarantined(first, now + 1))
        assertTrue(file.exists())
    }

    private fun clearState() {
        for (suffix in listOf("", ".bak", ".new")) {
            File(context.filesDir, "channel-availability-v1.bin" + suffix).delete()
        }
    }

    private fun channel(name: String, url: String) = Channel(name, name, "Test", null, url)

    companion object {
        private const val DAY_MS = 24 * 60 * 60 * 1000L
        private const val SIX_HOURS_MS = 6 * 60 * 60 * 1000L
    }
}
