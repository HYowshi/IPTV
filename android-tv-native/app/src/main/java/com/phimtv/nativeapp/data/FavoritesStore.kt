package com.phimtv.nativeapp.data

import android.content.Context
import java.text.Normalizer
import java.util.Locale

/** Display identity survives provider URL rotation; never stores provider URLs. */
class FavoritesStore(context: Context) {
    private val preferences = context.getSharedPreferences("channel-favorites", Context.MODE_PRIVATE)
    fun keys(): Set<String> = preferences.getStringSet("keys", emptySet())!!.toSet()
    fun toggle(channel: Channel): Boolean {
        val next = keys().toMutableSet()
        val key = key(channel)
        val added = if (key in next) { next.remove(key); false } else { next.add(key); true }
        preferences.edit().putStringSet("keys", next).apply()
        return added
    }
    companion object {
        fun key(channel: Channel): String = normalize(channel.name) + "\u001f" + normalize(channel.group)
        private fun normalize(text: String): String = Normalizer.normalize(text.trim(), Normalizer.Form.NFKC)
            .lowercase(Locale.ROOT).replace(Regex("\\s+"), " ")
    }
}
