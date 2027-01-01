package com.phimtv.nativeapp.data

import android.content.Context
import android.util.AtomicFile
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.security.MessageDigest
import java.util.Locale

/**
 * Local observations only; this store never opens a channel URL or edits a playlist.
 * Call these disk operations from a worker. The caller decides which playback errors are
 * endpoint failures, excluding offline/device/decoder errors and cancelled playback.
 */
class ChannelAvailabilityStore(context: Context) {
    private val stateFile = AtomicFile(File(context.filesDir, "channel-availability-v1.bin"))

    fun visibleChannels(channels: List<Channel>, nowMillis: Long = System.currentTimeMillis()): List<Channel> =
        synchronized(storageLock) {
            val hidden = readStates().filterValues { it.isQuarantined(nowMillis) }.keys
            if (hidden.isEmpty()) channels else channels.filterNot { endpointKey(it) in hidden }
        }

    fun isQuarantined(channel: Channel, nowMillis: Long = System.currentTimeMillis()): Boolean =
        synchronized(storageLock) { readStates()[endpointKey(channel)]?.isQuarantined(nowMillis) == true }

    fun quarantinedCount(channels: List<Channel>, nowMillis: Long = System.currentTimeMillis()): Int =
        channels.size - visibleChannels(channels, nowMillis).size

    /**
     * Returns whether the endpoint is now quarantined. A decisive endpoint error (e.g.
     * HTTP 404/410) hides it for one day; three transient endpoint failures within a day
     * hide it for six hours. Expiry makes it eligible for a user-initiated retry.
     */
    fun recordFailure(
        channel: Channel,
        decisive: Boolean = false,
        nowMillis: Long = System.currentTimeMillis(),
    ): Boolean = synchronized(storageLock) {
        require(nowMillis >= 0) { "Invalid observation time" }
        val states = readStates().filterValues { it.isRelevant(nowMillis) }.toMutableMap()
        val key = endpointKey(channel)
        val prior = states[key]
        // Duplicate callbacks must not extend an existing cooldown.
        if (prior?.isQuarantined(nowMillis) == true) return@synchronized true
        val inWindow = prior != null && prior.quarantineUntil == 0L &&
            nowMillis >= prior.firstFailureAt && nowMillis - prior.firstFailureAt < FAILURE_WINDOW_MS
        val failures = if (inWindow) requireNotNull(prior).failures + 1 else 1
        val duration = when {
            decisive -> DECISIVE_COOLDOWN_MS
            failures >= TRANSIENT_FAILURE_LIMIT -> TRANSIENT_COOLDOWN_MS
            else -> 0L
        }
        val state = FailureState(
            failures = failures.coerceAtMost(TRANSIENT_FAILURE_LIMIT),
            firstFailureAt = if (inWindow) requireNotNull(prior).firstFailureAt else nowMillis,
            lastFailureAt = nowMillis,
            quarantineUntil = if (duration == 0L) 0 else addBounded(nowMillis, duration),
        )
        states[key] = state
        val bounded = states.entries.sortedByDescending { it.value.lastFailureAt }
            .take(MAX_RECORDS).associate { it.toPair() }
        writeStates(bounded)
        state.isQuarantined(nowMillis)
    }

    /** A rendered frame clears both a cooldown and earlier transient failures. */
    fun recordSuccess(channel: Channel): Boolean = synchronized(storageLock) {
        val states = readStates().toMutableMap()
        val removed = states.remove(endpointKey(channel)) != null
        if (removed) writeStates(states)
        removed
    }

    private data class FailureState(
        val failures: Int,
        val firstFailureAt: Long,
        val lastFailureAt: Long,
        val quarantineUntil: Long,
    ) {
        fun isQuarantined(nowMillis: Long) = nowMillis >= lastFailureAt && nowMillis < quarantineUntil

        fun isRelevant(nowMillis: Long) = nowMillis >= lastFailureAt &&
            (isQuarantined(nowMillis) || nowMillis - lastFailureAt < FAILURE_WINDOW_MS)
    }

    private fun readStates(): Map<String, FailureState> = runCatching {
        stateFile.openRead().use { raw ->
            require(raw.channel.size() <= MAX_STATE_BYTES) { "Availability state exceeds size limit" }
            DataInputStream(raw.buffered()).use { input ->
                require(input.readInt() == FILE_MAGIC) { "Unsupported availability state" }
                val count = input.readInt()
                require(count in 0..MAX_RECORDS) { "Invalid availability state size" }
                buildMap {
                    repeat(count) {
                        val key = input.readUTF()
                        val state = FailureState(input.readInt(), input.readLong(), input.readLong(), input.readLong())
                        require(key.length == 64 && key.all { it in '0'..'9' || it in 'a'..'f' })
                        require(state.failures in 1..TRANSIENT_FAILURE_LIMIT && state.firstFailureAt >= 0 &&
                            state.lastFailureAt >= state.firstFailureAt &&
                            (state.quarantineUntil == 0L || state.quarantineUntil >= state.lastFailureAt))
                        put(key, state)
                    }
                    require(input.read() == -1) { "Unexpected availability state content" }
                }
            }
        }
    }.getOrDefault(emptyMap())

    private fun writeStates(states: Map<String, FailureState>) {
        val output = stateFile.startWrite()
        try {
            val data = DataOutputStream(output)
            data.writeInt(FILE_MAGIC)
            data.writeInt(states.size)
            for ((key, state) in states) {
                data.writeUTF(key)
                data.writeInt(state.failures)
                data.writeLong(state.firstFailureAt)
                data.writeLong(state.lastFailureAt)
                data.writeLong(state.quarantineUntil)
            }
            data.flush()
            stateFile.finishWrite(output)
        } catch (error: Exception) {
            stateFile.failWrite(output)
            throw error
        }
    }

    private fun endpointKey(channel: Channel): String {
        // Length prefixes avoid ambiguous boundaries. Only the fingerprint is persisted,
        // so query tokens and playback headers do not appear in the local state file.
        val identity = buildString {
            append(channel.streamUrl.length).append(':').append(channel.streamUrl)
            for ((name, value) in channel.headers.entries
                .map { it.key.lowercase(Locale.ROOT) to it.value }.sortedWith(compareBy({ it.first }, { it.second }))) {
                append(name.length).append(':').append(name)
                append(value.length).append(':').append(value)
            }
        }
        return MessageDigest.getInstance("SHA-256").digest(identity.toByteArray(Charsets.UTF_8))
            .joinToString("") { byte -> (byte.toInt() and 0xff).toString(16).padStart(2, '0') }
    }

    private fun addBounded(value: Long, delta: Long) = if (value > Long.MAX_VALUE - delta) Long.MAX_VALUE else value + delta

    companion object {
        private val storageLock = Any()
        private const val FILE_MAGIC = 0x43415631 // CAV1
        private const val MAX_RECORDS = 20_000
        private const val MAX_STATE_BYTES = 2 * 1024 * 1024L
        private const val TRANSIENT_FAILURE_LIMIT = 3
        private const val FAILURE_WINDOW_MS = 24 * 60 * 60 * 1000L
        private const val DECISIVE_COOLDOWN_MS = FAILURE_WINDOW_MS
        private const val TRANSIENT_COOLDOWN_MS = 6 * 60 * 60 * 1000L
    }
}
