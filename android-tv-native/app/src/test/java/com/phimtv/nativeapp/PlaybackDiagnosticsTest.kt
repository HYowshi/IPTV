package com.phimtv.nativeapp

import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLHandshakeException

@UnstableApi
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28])
class PlaybackDiagnosticsTest {
    private val privateMessage = "https://example.invalid/private?token=DO_NOT_DISPLAY"

    @Test
    fun identifiesDnsWithoutExposingTheExceptionMessage() {
        val result = describe(UnknownHostException(privateMessage))
        assertTrue(result.contains("DNS"))
        assertFalse(result.contains("DO_NOT_DISPLAY"))
        assertFalse(result.contains("example.invalid"))
    }

    @Test
    fun distinguishesCertificateFailureFromOrdinaryNetworkFailure() {
        val result = describe(SSLHandshakeException(privateMessage))
        assertTrue(result.contains("TLS"))
        assertTrue(result.contains("ngày giờ"))
        assertFalse(result.contains("DO_NOT_DISPLAY"))
    }

    @Test
    fun distinguishesTimeoutFromUnsupportedDecoder() {
        assertTrue(describe(SocketTimeoutException(privateMessage)).contains("quá chậm"))
        val decoder = PlaybackException(privateMessage, null, PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED)
        val result = PlaybackDiagnostics.describe(decoder)
        assertTrue(result.contains("Bộ giải mã"))
        assertFalse(result.contains("DO_NOT_DISPLAY"))
    }

    private fun describe(cause: Throwable) = PlaybackDiagnostics.describe(
        PlaybackException(privateMessage, cause, PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED),
    )
}
