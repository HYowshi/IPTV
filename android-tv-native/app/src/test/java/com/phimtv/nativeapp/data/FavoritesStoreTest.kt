package com.phimtv.nativeapp.data

import android.content.Context
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28])
class FavoritesStoreTest {
    private lateinit var context: Context
    private val channel = Channel("old-id", "News One", "National", null, "https://example.invalid/old?token=synthetic")

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        clearFavorites()
    }

    @After
    fun tearDown() = clearFavorites()

    @Test
    fun togglePersistsAcrossRecreationAndRemovesAnExistingFavorite() {
        assertTrue(FavoritesStore(context).toggle(channel))
        assertEquals(setOf(FavoritesStore.key(channel)), FavoritesStore(context).keys())

        assertFalse(FavoritesStore(context).toggle(channel))
        assertTrue(FavoritesStore(context).keys().isEmpty())
    }

    @Test
    fun favoriteSurvivesStreamUrlIdAndHeaderRotation() {
        val store = FavoritesStore(context)
        store.toggle(channel)
        val rotated = channel.copy(
            id = "replacement-id",
            streamUrl = "https://example.invalid/replacement",
            headers = mapOf("Referer" to "https://example.invalid/new"),
        )

        assertTrue(FavoritesStore.key(rotated) in FavoritesStore(context).keys())
        assertFalse(store.keys().single().contains("example.invalid"))
        assertFalse(store.toggle(rotated))
        assertTrue(store.keys().isEmpty())
    }

    @Test
    fun matchingUsesNormalizedNameAndGroupWhileDifferentGroupsRemainDistinct() {
        val reformatted = channel.copy(name = "  NEWS   ONE  ", group = " Ｎａｔｉｏｎａｌ ")

        assertEquals(FavoritesStore.key(channel), FavoritesStore.key(reformatted))
        assertNotEquals(FavoritesStore.key(channel), FavoritesStore.key(channel.copy(group = "Regional")))
        assertNotEquals(FavoritesStore.key(channel), FavoritesStore.key(channel.copy(name = "News Two")))
    }

    @Test
    fun returnedKeysAreAnIndependentSnapshot() {
        val store = FavoritesStore(context)
        store.toggle(channel)
        val snapshot = store.keys()

        store.toggle(channel)

        assertEquals(setOf(FavoritesStore.key(channel)), snapshot)
        assertTrue(store.keys().isEmpty())
    }

    private fun clearFavorites() {
        context.getSharedPreferences("channel-favorites", Context.MODE_PRIVATE).edit().clear().commit()
    }
}
