package com.phimtv.nativeapp.data

import java.net.URI
import java.net.URLDecoder
import java.util.Locale

/** Reads playlist metadata only. It never fetches a URL or processes media/key data. */
object M3uParser {
    private const val MAX_CHANNELS = 20_000
    private const val MAX_LINE_LENGTH = 65_536
    private const val MAX_HEADER_LENGTH = 4_096
    private const val UNSUPPORTED_PROTECTION =
        "DRM, license, or key directives are not supported."
    private val protectionToken = Regex("(^|[-_.])(drm|license|licence|key|keys|encryption)([-_.]|$)", RegexOption.IGNORE_CASE)
    private val encodedNewline = Regex("%0[ad]", RegexOption.IGNORE_CASE)

    fun parse(text: String, sourceUrl: String? = null): List<Channel> {
        val base = sourceUrl?.let { httpUri(it, null) }
        val channels = linkedMapOf<Pair<String, String>, Channel>()
        var pending = Entry()
        var protectedManifest = false

        for (rawLine in text.removePrefix("\uFEFF").lineSequence()) {
            val line = rawLine.trim()
            if (line.isEmpty()) continue
            if (line.startsWith('#')) {
                val tag = line.substringBefore(':').substringBefore('=').uppercase(Locale.ROOT)
                if (line.length > MAX_LINE_LENGTH) {
                    when {
                        tag == "#EXT-X-KEY" || tag == "#EXT-X-SESSION-KEY" -> protectedManifest = true
                        isProtectionDirective(tag, line) -> pending.unsupported = true
                        tag == "#EXTINF" -> pending = Entry()
                    }
                    continue
                }
                when (tag) {
                    "#EXTINF" -> {
                        // A new EXTINF discards an unfinished entry. Directives before its
                        // first EXTINF are retained for the next stream.
                        val prefix = if (pending.hasInfo) Entry() else pending
                        val info = parseInfo(line.substringAfter(':', ""))
                        pending = info.copy(
                            group = info.group.ifBlank { prefix.group },
                            headers = prefix.headers,
                            unsupported = info.unsupported || prefix.unsupported,
                        )
                    }
                    "#EXTGRP" -> {
                        val group = line.substringAfter(':', "").trim()
                        if (group.isNotEmpty()) pending.group = group
                    }
                    "#EXT-X-KEY", "#EXT-X-SESSION-KEY" -> {
                        // HLS key declarations have manifest-wide scope. We deliberately
                        // do not inspect the declaration's payload, even METHOD=NONE.
                        protectedManifest = true
                    }
                    else -> {
                        if (isProtectionDirective(tag, line)) {
                            pending.unsupported = true
                        } else if (tag == "#EXTVLCOPT") {
                            parseVlcHeader(line)?.let { (name, value) ->
                                pending.headers[name] = value
                            }
                        }
                    }
                }
                continue
            }

            val entry = pending
            pending = Entry()
            if (line.length > MAX_LINE_LENGTH) continue
            val address = line.substringBefore('|').trim()
            val stream = httpUri(address, base)?.toASCIIString() ?: continue
            val name = entry.name.ifBlank { entry.tvgName }.ifBlank { "Unnamed channel" }
            val headers = LinkedHashMap(entry.headers)
            if ('|' in line) parsePipeHeaders(line.substringAfter('|'), headers)
            val key = name to stream
            val reason = if (entry.unsupported) UNSUPPORTED_PROTECTION else null
            val previous = channels[key]
            if (previous == null) {
                // Continue scanning after the cap so later manifest-wide key
                // declarations can still mark retained entries unsupported.
                if (channels.size >= MAX_CHANNELS) continue
                channels[key] = Channel(
                    id = stableId(name, stream),
                    name = name,
                    group = entry.group.ifBlank { "Other" },
                    logoUrl = entry.logo?.let { httpUri(it, base)?.toASCIIString() },
                    streamUrl = stream,
                    headers = headers.toMap(),
                    unsupportedReason = reason,
                )
            } else if (reason != null && previous.unsupportedReason == null) {
                // A duplicate must not remove an explicit protection warning.
                channels[key] = previous.copy(unsupportedReason = reason)
            }
        }
        return if (protectedManifest) {
            channels.values.map { it.copy(unsupportedReason = UNSUPPORTED_PROTECTION) }
        } else {
            channels.values.toList()
        }
    }

    private data class Entry(
        var name: String = "",
        var tvgName: String = "",
        var group: String = "",
        var logo: String? = null,
        val headers: MutableMap<String, String> = linkedMapOf(),
        var unsupported: Boolean = false,
        val hasInfo: Boolean = false,
    )

    private fun parseInfo(body: String): Entry {
        var quote: Char? = null
        var separator = -1
        for (index in body.indices) {
            val char = body[index]
            if (quote != null) {
                if (char == quote) quote = null
            } else if (char == '"' || char == '\'') {
                quote = char
            } else if (char == ',') {
                separator = index
                break
            }
        }
        val entry = Entry(
            name = if (separator >= 0) body.substring(separator + 1).trim() else "",
            hasInfo = true,
        )
        val attributes = if (separator >= 0) body.substring(0, separator) else body
        var cursor = 0
        while (cursor < attributes.length) {
            while (cursor < attributes.length && attributes[cursor].isWhitespace()) cursor++
            val keyStart = cursor
            while (cursor < attributes.length && !attributes[cursor].isWhitespace() && attributes[cursor] != '=') cursor++
            val key = attributes.substring(keyStart, cursor).lowercase(Locale.ROOT)
            while (cursor < attributes.length && attributes[cursor].isWhitespace()) cursor++
            if (cursor >= attributes.length || attributes[cursor] != '=') continue
            cursor++
            while (cursor < attributes.length && attributes[cursor].isWhitespace()) cursor++
            val delimiter = attributes.getOrNull(cursor)?.takeIf { it == '"' || it == '\'' }
            if (delimiter != null) cursor++
            val valueStart = cursor
            if (delimiter != null) {
                while (cursor < attributes.length && attributes[cursor] != delimiter) cursor++
            } else {
                while (cursor < attributes.length && !attributes[cursor].isWhitespace()) cursor++
            }
            // Only metadata values are extracted; protection payloads are skipped.
            when (key) {
                "tvg-name" -> entry.tvgName = attributes.substring(valueStart, cursor).trim()
                "group-title" -> entry.group = attributes.substring(valueStart, cursor).trim()
                "tvg-logo" -> entry.logo = attributes.substring(valueStart, cursor).trim().ifEmpty { null }
                else -> if (isProtectionName(key)) entry.unsupported = true
            }
            if (delimiter != null && cursor < attributes.length) cursor++
        }
        return entry
    }

    private fun isProtectionDirective(tag: String, line: String): Boolean {
        if (isProtectionName(tag.removePrefix("#")) ||
            tag in setOf("#EXTDRM", "#EXTLICENSE", "#EXTLICENCE", "#EXTKEY")
        ) return true
        if (tag != "#KODIPROP" && tag != "#EXTVLCOPT") return false
        val optionName = line.substringAfter(':', "").substringBefore('=').trim()
        return isProtectionName(optionName)
    }

    private fun isProtectionName(name: String): Boolean = protectionToken.containsMatchIn(name)

    private fun parseVlcHeader(line: String): Pair<String, String>? {
        val option = line.substringAfter(':', "")
        if ('=' !in option) return null
        val name = headerName(option.substringBefore('=')) ?: return null
        var value = option.substringAfter('=').trim()
        if (value.length >= 2 && (value.first() == '"' || value.first() == '\'') && value.last() == value.first()) {
            value = value.substring(1, value.length - 1)
        }
        return safeHeader(value)?.let { name to it }
    }

    private fun parsePipeHeaders(value: String, output: MutableMap<String, String>) {
        for (item in value.split('&')) {
            if ('=' !in item) continue
            val name = decode(item.substringBefore('='))?.let(::headerName) ?: continue
            val decoded = decode(item.substringAfter('=')) ?: continue
            safeHeader(decoded)?.let { output[name] = it }
        }
    }

    private fun headerName(value: String): String? = when (value.trim().lowercase(Locale.ROOT)) {
        "user-agent", "http-user-agent", "useragent" -> "User-Agent"
        "referer", "referrer", "http-referer", "http-referrer" -> "Referer"
        "origin", "http-origin" -> "Origin"
        else -> null
    }

    private fun decode(value: String): String? = try {
        URLDecoder.decode(value, Charsets.UTF_8.name())
    } catch (_: IllegalArgumentException) {
        null
    }

    private fun safeHeader(value: String): String? {
        if (value.length > MAX_HEADER_LENGTH || value.any { it.code < 32 || it.code == 127 } ||
            encodedNewline.containsMatchIn(value)
        ) return null
        return value.trim().ifEmpty { null }
    }

    private fun httpUri(value: String, base: URI?): URI? = try {
        if (value.isBlank() || value.any { it.code < 32 || it.code == 127 }) {
            null
        } else {
            val candidate = URI(value)
            val resolved = if (candidate.isAbsolute) candidate else base?.resolve(candidate)
            resolved?.takeIf {
                (it.scheme.equals("http", ignoreCase = true) || it.scheme.equals("https", ignoreCase = true)) &&
                    !it.isOpaque && !it.host.isNullOrBlank() && it.port in -1..65535
            }
        }
    } catch (_: IllegalArgumentException) {
        null
    } catch (_: java.net.URISyntaxException) {
        null
    }

    /** FNV-1a provides a deterministic identifier; it is not used for security. */
    private fun stableId(name: String, stream: String): String {
        var hash = -3750763034362895579L
        for (byte in (name + '\u0000' + stream).toByteArray(Charsets.UTF_8)) {
            hash = (hash xor (byte.toLong() and 0xff)) * 1099511628211L
        }
        return "channel_" + java.lang.Long.toUnsignedString(hash, 16)
    }
}
