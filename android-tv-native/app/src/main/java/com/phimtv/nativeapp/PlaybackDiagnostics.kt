package com.phimtv.nativeapp

import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLException

/** Show useful causes without provider addresses, tokens or response bodies. */
@UnstableApi
object PlaybackDiagnostics {
    fun describe(error: PlaybackException): String {
        val causes = generateSequence<Throwable>(error) { it.cause }.take(12).toList()
        val http = causes.filterIsInstance<HttpDataSource.InvalidResponseCodeException>().firstOrNull()
        val code = error.errorCodeName + (http?.let { " · HTTP " + it.responseCode } ?: "")
        val help = when {
            http?.responseCode == 401 || http?.responseCode == 403 -> "Máy chủ từ chối truy cập. Link có thể hết hạn hoặc cần quyền truy cập; hãy cập nhật kênh."
            http?.responseCode == 404 || http?.responseCode == 410 -> "Máy chủ không còn đường dẫn này. Hãy cập nhật kênh."
            http?.responseCode == 429 -> "Máy chủ giới hạn yêu cầu. Chờ một lúc rồi thử lại."
            http != null -> "Máy chủ nguồn trả lỗi. Thử nguồn khác hoặc thử lại sau."
            causes.any { it is SSLException } -> "Không xác thực được kết nối TLS. Kiểm tra ngày giờ của box và chứng chỉ máy chủ."
            causes.any { it is UnknownHostException } -> "Không tìm được máy chủ qua DNS. Kiểm tra kết nối mạng hoặc DNS."
            causes.any { it is SocketTimeoutException } -> "Máy chủ phản hồi quá chậm. Kiểm tra mạng rồi thử lại."
            causes.any { it is ConnectException } -> "Không kết nối được máy chủ. Kiểm tra mạng và địa chỉ nguồn."
            error.errorCode in setOf(
                PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
                PlaybackException.ERROR_CODE_DECODER_QUERY_FAILED,
                PlaybackException.ERROR_CODE_DECODING_FAILED,
                PlaybackException.ERROR_CODE_DECODING_FORMAT_EXCEEDS_CAPABILITIES,
                PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED,
            ) -> "Bộ giải mã trên box không xử lý được video này. Thử nguồn H.264/AAC hoặc chất lượng thấp hơn."
            error.errorCode in 3000..3999 -> "Không đọc được định dạng dữ liệu nguồn. Link có thể trả trang web thay vì video hoặc manifest."
            error.errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED -> "Kết nối nguồn thất bại. Kiểm tra mạng, DNS và máy chủ."
            else -> "Ghi lại mã lỗi này cùng tên kênh để kiểm tra tiếp."
        }
        return "$code\n$help"
    }
}
