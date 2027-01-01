package com.phimtv.nativeapp.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class M3uParserTest {
    @Test
    fun parsesBomCrLfAndCommasInsideQuotedAttributes() {
        val text = "\uFEFF#EXTM3U\r\n" +
            "#EXTINF:-1 tvg-name=\"Fallback, HD\" tvg-logo=\"https://images.example/logo,a.png\" group-title=\"News, World\",News, HD\r\n" +
            "https://streams.example/news.m3u8\r\n"

        val channel = M3uParser.parse(text).single()

        assertEquals("News, HD", channel.name)
        assertEquals("News, World", channel.group)
        assertEquals("https://images.example/logo,a.png", channel.logoUrl)
        assertEquals("https://streams.example/news.m3u8", channel.streamUrl)
        assertNull(channel.unsupportedReason)
    }

    @Test
    fun usesTvgNameWhenDisplayNameIsBlankAndAcceptsSingleQuotes() {
        val channel = M3uParser.parse(
            """
            #EXTM3U
            #extinf:-1 tvg-name = 'VTV Một' group-title='Việt Nam',
            https://streams.example/vtv1
            """.trimIndent(),
        ).single()

        assertEquals("VTV Một", channel.name)
        assertEquals("Việt Nam", channel.group)
        assertNull(channel.logoUrl)
    }

    @Test
    fun extgrpOverridesAttributeForOneEntryOnly() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1 group-title="Old",One
            #EXTGRP:Sports
            https://streams.example/one
            #EXTINF:-1,Two
            https://streams.example/two
            """.trimIndent(),
        )

        assertEquals(listOf("Sports", "Other"), channels.map { it.group })
    }

    @Test
    fun resolvesRelativeStreamsAndLogosAgainstHttpSource() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1 tvg-logo="../images/logo.png",One
            ../live/one.m3u8?token=abc
            #EXTINF:-1,Two
            //cdn.example/live/two
            """.trimIndent(),
            sourceUrl = "https://provider.example/lists/region/playlist.m3u?auth=123",
        )

        assertEquals("https://provider.example/lists/live/one.m3u8?token=abc", channels[0].streamUrl)
        assertEquals("https://provider.example/lists/images/logo.png", channels[0].logoUrl)
        assertEquals("https://cdn.example/live/two", channels[1].streamUrl)
    }

    @Test
    fun relativeAddressesNeedAValidHttpSource() {
        val text = "#EXTINF:-1,Relative\nstream.m3u8\n#EXTINF:-1,Absolute\nhttps://streams.example/absolute"

        assertEquals(listOf("Absolute"), M3uParser.parse(text).map { it.name })
        assertEquals(listOf("Absolute"), M3uParser.parse(text, "file:///tmp/list.m3u").map { it.name })
        assertEquals(listOf("Absolute"), M3uParser.parse(text, "not a URL").map { it.name })
    }

    @Test
    fun skipsMalformedAndNonHttpAddressesWithoutLocalFileAccess() {
        val rejected = listOf(
            "file:///etc/passwd",
            "content://media/private",
            "data:text/plain,hello",
            "ftp://provider.example/live",
            "javascript:alert(1)",
            "C:\\private\\stream.ts",
            "http:/missing-host",
            "https://",
            "https://bad host.example/live",
            "https://streams.example:70000/live",
        )
        val text = rejected.joinToString("\n") { "#EXTINF:-1,Invalid\n$it" } +
            "\n# This comment mentions https://ignored.example/live\n#EXTINF:-1,Valid\nHTTP://streams.example/live"

        val channel = M3uParser.parse(text).single()

        assertEquals("Valid", channel.name)
        assertEquals("HTTP://streams.example/live", channel.streamUrl)
    }

    @Test
    fun ignoresUnsafeOrInvalidLogoAddresses() {
        val channel = M3uParser.parse(
            "#EXTINF:-1 tvg-logo=\"file:///private/logo.png\",One\nhttps://streams.example/one",
        ).single()

        assertNull(channel.logoUrl)
    }

    @Test
    fun readsVlcUserAgentRefererAndOriginHeaders() {
        val channel = M3uParser.parse(
            """
            #EXTINF:-1,One
            #EXTVLCOPT:http-user-agent=My TV/1.0
            #extvlcopt:http-referrer=https://portal.example/watch?id=1
            #EXTVLCOPT:http-origin="https://portal.example"
            https://streams.example/one
            """.trimIndent(),
        ).single()

        assertEquals(
            mapOf(
                "User-Agent" to "My TV/1.0",
                "Referer" to "https://portal.example/watch?id=1",
                "Origin" to "https://portal.example",
            ),
            channel.headers,
        )
    }

    @Test
    fun pipeHeadersAreDecodedRemovedFromUrlAndOverrideVlcHeaders() {
        val channel = M3uParser.parse(
            """
            #EXTINF:-1,One
            #EXTVLCOPT:http-user-agent=Old Agent
            https://streams.example/live?token=a%2Bb|User-Agent=TV+Player%2F2&Referer=https%3A%2F%2Fportal.example%2Fwatch%3Fa%3D1%26b%3D2&Origin=https%3A%2F%2Fportal.example
            """.trimIndent(),
        ).single()

        assertEquals("https://streams.example/live?token=a%2Bb", channel.streamUrl)
        assertEquals("TV Player/2", channel.headers["User-Agent"])
        assertEquals("https://portal.example/watch?a=1&b=2", channel.headers["Referer"])
        assertEquals("https://portal.example", channel.headers["Origin"])
    }

    @Test
    fun onlyAllowsOrdinaryPlaybackHeaders() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1,One
            #EXTVLCOPT:http-cookie=secret
            #EXTVLCOPT:http-user-agent=TV
            https://streams.example/one|Authorization=secret&Cookie=secret&X-Other=value
            #EXTINF:-1,Two
            https://streams.example/two
            """.trimIndent(),
        )

        assertEquals(mapOf("User-Agent" to "TV"), channels[0].headers)
        assertTrue(channels[1].headers.isEmpty())
    }

    @Test
    fun rejectsEncodedNewlineAndControlCharacterHeaderInjection() {
        val channel = M3uParser.parse(
            """
            #EXTINF:-1,One
            #EXTVLCOPT:http-origin=https://portal.example%0D%0AX-Evil:yes
            https://streams.example/one|User-Agent=Good%0d%0aX-Evil%3Ayes&Referer=bad%00value
            """.trimIndent(),
        ).single()

        assertTrue(channel.headers.isEmpty())
        assertEquals("One", channel.name)
    }

    @Test
    fun rejectsNestedEncodedNewlinesAndMalformedPercentEscapes() {
        val channel = M3uParser.parse(
            "https://streams.example/one|User-Agent=Good%250d%250aEvil&Referer=bad%QQ&Origin=https%3A%2F%2Fportal.example",
        ).single()

        assertEquals(mapOf("Origin" to "https://portal.example"), channel.headers)
    }

    @Test
    fun actualLineBreaksCannotAppearInAHeaderValue() {
        val channels = M3uParser.parse(
            "#EXTINF:-1,One\n#EXTVLCOPT:http-user-agent=TV\r\nX-Evil: yes\nhttps://streams.example/one",
        )

        assertEquals(1, channels.size)
        assertTrue(channels.single().headers.isEmpty())
    }

    @Test
    fun deduplicatesExactNameAndUrlButKeepsOtherNamesAndUrls() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1,News
            https://streams.example/one
            #EXTINF:-1,News
            https://streams.example/two
            #EXTINF:-1,News
            https://streams.example/one
            #EXTINF:-1,News alternate
            https://streams.example/one
            """.trimIndent(),
        )

        assertEquals(listOf("News", "News", "News alternate"), channels.map { it.name })
        assertEquals(3, channels.map { it.id }.toSet().size)
    }

    @Test
    fun channelIdentifiersAreStableAcrossOrderingAndReloads() {
        val one = "#EXTINF:-1,One\nhttps://streams.example/one"
        val two = "#EXTINF:-1,Two\nhttps://streams.example/two"
        val first = M3uParser.parse("$one\n$two")
        val reordered = M3uParser.parse("$two\n$one")

        assertEquals(first[0].id, reordered[1].id)
        assertEquals(first[1].id, reordered[0].id)
        assertEquals(first, M3uParser.parse("$one\n$two"))
        assertNotEquals(first[0].id, first[1].id)
    }

    @Test
    fun invalidUrlsAndNewExtinfDoNotLeakPreviousMetadata() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1 group-title="Discarded",Invalid
            #EXTVLCOPT:http-user-agent=Discarded
            file:///private/live
            https://streams.example/bare
            #EXTINF:-1 group-title="Discarded",Unfinished
            #EXTVLCOPT:http-user-agent=Discarded
            #EXTINF:-1,Final
            https://streams.example/final
            """.trimIndent(),
        )

        assertEquals(listOf("Unnamed channel", "Final"), channels.map { it.name })
        assertTrue(channels.all { it.group == "Other" && it.headers.isEmpty() })
    }

    @Test
    fun directivesBeforeFirstExtinfApplyToTheNextStream() {
        val channel = M3uParser.parse(
            """
            #EXTM3U
            #EXTGRP:Regional
            #EXTVLCOPT:http-user-agent=TV
            #EXTINF:-1,One
            https://streams.example/one
            """.trimIndent(),
        ).single()

        assertEquals("Regional", channel.group)
        assertEquals(mapOf("User-Agent" to "TV"), channel.headers)
    }

    @Test
    fun marksKodiProtectionDirectivesUnsupportedWithoutUsingTheirPayload() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1,Protected
            #KODIPROP:inputstream.adaptive.license_type=example.protection
            #KODIPROP:inputstream.adaptive.license_key=opaque-payload-that-must-not-be-used
            https://streams.example/protected.mpd
            #EXTINF:-1,Clear
            #KODIPROP:inputstream.adaptive.manifest_type=hls
            https://streams.example/clear.m3u8
            """.trimIndent(),
        )

        assertNotNull(channels[0].unsupportedReason)
        assertFalse(channels[0].unsupportedReason!!.contains("opaque-payload"))
        assertTrue(channels[0].headers.isEmpty())
        assertNull(channels[1].unsupportedReason)
    }

    @Test
    fun recognizesExplicitProtectionTagsAndAttributeNames() {
        val channels = M3uParser.parse(
            """
            #EXTINF:-1,One
            #EXTDRM:opaque
            https://streams.example/one
            #EXTINF:-1 license_key="opaque",Two
            https://streams.example/two
            #EXTINF:-1,Three
            #EXTVLCOPT:drm-license-url=opaque
            https://streams.example/three
            """.trimIndent(),
        )

        assertEquals(3, channels.size)
        assertTrue(channels.all { it.unsupportedReason != null })
        assertEquals(1, channels.map { it.unsupportedReason }.toSet().size)
    }

    @Test
    fun hlsKeyTagsMarkTheWholeManifestUnsupportedIncludingEarlierEntries() {
        val channels = M3uParser.parse(
            """
            #EXTM3U
            #EXTINF:4,First
            https://streams.example/first.ts
            #EXT-X-KEY:opaque-payload-that-must-not-be-used
            #EXTINF:4,Second
            https://streams.example/second.ts
            """.trimIndent(),
        )

        assertEquals(2, channels.size)
        assertTrue(channels.all { it.unsupportedReason != null })
        assertFalse(channels.any { it.unsupportedReason!!.contains("opaque-payload") })
    }

    @Test
    fun duplicateDoesNotSuppressAnExplicitProtectionWarning() {
        val channel = M3uParser.parse(
            """
            #EXTINF:-1,One
            https://streams.example/one
            #EXTINF:-1,One
            #KODIPROP:inputstream.adaptive.drm=opaque
            https://streams.example/one
            """.trimIndent(),
        ).single()

        assertNotNull(channel.unsupportedReason)
    }

    @Test(timeout = 5_000)
    fun malformedAttributesAndCommentsDoNotHangOrInventUrls() {
        val channels = M3uParser.parse(
            """
            #EXTM3U
            #EXTINF:-1 = = broken tvg-name="Unclosed,attribute
            # arbitrary comment, https://ignored.example/live
            not a URL
            #EXTINF:-1,Good
            https://streams.example/good
            #EXTINF:-1,Incomplete
            """.trimIndent(),
        )

        assertEquals(listOf("Good"), channels.map { it.name })
    }

    @Test
    fun ignoresExcessivelyLongLines() {
        val text = "#EXTINF:-1," + "x".repeat(70_000) +
            "\nhttps://streams.example/bare\n#EXTINF:-1,Good\nhttps://streams.example/good"

        val channels = M3uParser.parse(text)

        assertEquals(listOf("Unnamed channel", "Good"), channels.map { it.name })
    }

    @Test
    fun oversizedProtectionPayloadsStillProduceAGenericWarning() {
        val text = "#EXTINF:-1,One\n#KODIPROP:inputstream.adaptive.license_key=" +
            "x".repeat(70_000) + "\nhttps://streams.example/one"

        val channel = M3uParser.parse(text).single()

        assertEquals("One", channel.name)
        assertNotNull(channel.unsupportedReason)
        assertTrue(channel.unsupportedReason!!.length < 100)
    }

    @Test
    fun capsPlaylistSizeAtTwentyThousandChannels() {
        val text = buildString {
            repeat(20_010) { index ->
                append("#EXTINF:-1,Channel $index\nhttps://streams.example/$index\n")
            }
            append("#EXT-X-SESSION-KEY:opaque")
        }

        val channels = M3uParser.parse(text)

        assertEquals(20_000, channels.size)
        assertEquals("Channel 19999", channels.last().name)
        assertTrue(channels.all { it.unsupportedReason != null })
    }

    @Test
    fun emptyAndCommentsOnlyPlaylistsAreEmpty() {
        assertTrue(M3uParser.parse("").isEmpty())
        assertTrue(M3uParser.parse("\uFEFF#EXTM3U\r\n\r\n# comment\r\n").isEmpty())
    }
}
