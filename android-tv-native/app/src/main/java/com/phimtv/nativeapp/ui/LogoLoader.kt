package com.phimtv.nativeapp.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.drawable.Drawable
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.os.SystemClock
import android.util.LruCache
import android.widget.ImageView
import com.phimtv.nativeapp.R
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.lang.ref.WeakReference
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.security.MessageDigest
import java.util.Locale
import java.util.WeakHashMap
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.FutureTask
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ThreadFactory
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.max
import kotlin.math.roundToInt

/**
 * Small, lifecycle-scoped channel-logo loader without an image-library dependency.
 *
 * Call [load] and [clear] on the main thread and [close] when the owning screen is
 * destroyed. Background work and posted results retain views only weakly.
 */
class LogoLoader(context: Context) : Closeable {
    // Keep only a File, never the supplied Activity or its Context.
    private val diskDirectory = File(context.applicationContext.cacheDir, "channel-logos-v1")
    private val mainHandler = Handler(Looper.getMainLooper())
    private val stateLock = Any()
    private val targets = WeakHashMap<ImageView, Target>()
    private val inFlight = HashMap<String, FetchWork>()
    private val failures = LruCache<String, Long>(MAX_FAILURE_ENTRIES)
    private val memory = object : LruCache<String, Bitmap>(MEMORY_BYTES) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.allocationByteCount
    }
    private val threadNumber = AtomicInteger()
    private val executor = ThreadPoolExecutor(
        WORKER_COUNT,
        WORKER_COUNT,
        30L,
        TimeUnit.SECONDS,
        ArrayBlockingQueue(MAX_QUEUED_REQUESTS),
        ThreadFactory { runnable ->
            Thread(
                {
                    Process.setThreadPriority(Process.THREAD_PRIORITY_BACKGROUND)
                    runnable.run()
                },
                "PhimTvLogo-${threadNumber.incrementAndGet()}",
            ).apply { isDaemon = true }
        },
        ThreadPoolExecutor.AbortPolicy(),
    ).apply { allowCoreThreadTimeOut(true) }

    @Volatile
    private var closed = false
    private var nextRequestId = 0L
    // Accessed only while holding DISK_LOCK.
    private var diskInitialized = false

    /** Starts a bounded request; missing/failed URLs retain the supplied local fallback. */
    fun load(imageView: ImageView, url: String?, fallback: Drawable? = null) {
        requireMainThread()
        detach(imageView)
        if (fallback != null) imageView.setImageDrawable(fallback)
        else imageView.setImageResource(R.drawable.ic_channel)
        if (closed) return

        val key = normalizeUrl(url) ?: return
        memory.get(key)?.let {
            imageView.setImageBitmap(it)
            return
        }

        val target = Target(++nextRequestId, key)
        val subscriber = Subscriber(target.id, WeakReference(imageView))
        var workToStart: FetchWork? = null
        val accepted = synchronized(stateLock) {
            if (closed) return@synchronized false
            val retryAt = failures.get(key)
            if (retryAt != null) {
                if (retryAt > SystemClock.elapsedRealtime()) return@synchronized false
                failures.remove(key)
            }

            val existing = inFlight[key]
            if (existing != null) {
                existing.subscribers.entries.removeAll { it.value.view.get() == null }
                if (existing.subscribers.size >= MAX_SUBSCRIBERS_PER_REQUEST) {
                    return@synchronized false
                }
                existing.subscribers[target.id] = subscriber
            } else {
                FetchWork(key).also {
                    it.subscribers[target.id] = subscriber
                    inFlight[key] = it
                    workToStart = it
                }
            }
            true
        }
        if (!accepted) return
        targets[imageView] = target

        workToStart?.let { work ->
            try {
                executor.execute(work.future)
            } catch (_: RejectedExecutionException) {
                // Queue saturation has a short backoff, rather than a network-failure penalty.
                work.cancel()
                complete(work, null, OVERLOAD_RETRY_MS, allowCancelled = true)
            }
        }
    }

    /** Cancels this view's subscription before it is reused by RecyclerView. */
    fun clear(imageView: ImageView) {
        requireMainThread()
        detach(imageView)
        imageView.setImageResource(R.drawable.ic_channel)
    }

    /** Idempotent; does not wait on network I/O and may be called from any thread. */
    override fun close() {
        val work = synchronized(stateLock) {
            if (closed) return
            closed = true
            val pending = inFlight.values.toList()
            inFlight.clear()
            pending.forEach { it.subscribers.clear() }
            failures.evictAll()
            memory.evictAll()
            pending
        }
        work.forEach { it.cancel() }
        executor.shutdownNow()
        mainHandler.removeCallbacksAndMessages(null)
        if (Looper.myLooper() == Looper.getMainLooper()) {
            targets.clear()
        } else {
            mainHandler.post { targets.clear() }
        }
    }

    private fun detach(imageView: ImageView) {
        val target = targets.remove(imageView) ?: return
        val abandoned = synchronized(stateLock) {
            val work = inFlight[target.key] ?: return@synchronized null
            work.subscribers.remove(target.id)
            // Collected views should not keep an otherwise abandoned request running.
            work.subscribers.entries.removeAll { it.value.view.get() == null }
            if (work.subscribers.isEmpty()) {
                inFlight.remove(target.key)
                work
            } else {
                null
            }
        }
        abandoned?.cancel()
    }

    private inner class FetchWork(val key: String) {
        val subscribers = LinkedHashMap<Long, Subscriber>()
        val cancelled = AtomicBoolean()
        val connection = AtomicReference<HttpURLConnection?>()
        val future = FutureTask<Unit> { fetch(this) }
        var deadlineMs = Long.MAX_VALUE

        fun stopped(): Boolean = closed || cancelled.get() || Thread.currentThread().isInterrupted ||
            SystemClock.elapsedRealtime() >= deadlineMs

        fun cancel() {
            cancelled.set(true)
            future.cancel(true)
            executor.remove(future)
            // Called while RecyclerView recycles a row on the main thread. Avoid
            // HttpURLConnection.disconnect() here: platform implementations can
            // contend with the network thread. fetch() closes it in its finally.
        }
    }

    private fun fetch(work: FetchWork) {
        var bitmap: Bitmap? = null
        work.deadlineMs = SystemClock.elapsedRealtime() + MAX_REQUEST_MS
        try {
            if (work.stopped()) return
            bitmap = memory.get(work.key)
            if (bitmap == null) {
                val cached = readDisk(work)
                if (cached != null && !work.stopped()) {
                    bitmap = decode(cached)
                    if (bitmap == null) removeDisk(work.key)
                }
            }
            if (bitmap == null && !work.stopped()) {
                val bytes = download(work)
                if (bytes != null && !work.stopped()) {
                    bitmap = decode(bytes)
                    if (bitmap != null && !work.stopped()) writeDisk(work, bytes)
                }
            }
        } catch (_: IOException) {
            // Bad hosts, timeouts, corrupt cache entries, and offline devices use the icon.
        } catch (_: RuntimeException) {
            // Covers malformed decoder input and filesystem/security failures.
        } finally {
            disconnect(work.connection.getAndSet(null))
            complete(work, bitmap, FAILURE_RETRY_MS)
        }
    }

    private fun complete(
        work: FetchWork,
        bitmap: Bitmap?,
        retryMs: Long,
        allowCancelled: Boolean = false,
    ) {
        val subscribers: List<Subscriber> = synchronized(stateLock) {
            if (inFlight[work.key] !== work) return@synchronized emptyList()
            inFlight.remove(work.key)
            val current = work.subscribers.values.toList()
            work.subscribers.clear()
            if (closed || (work.cancelled.get() && !allowCancelled)) {
                return@synchronized emptyList()
            }
            if (bitmap != null) {
                memory.put(work.key, bitmap)
                failures.remove(work.key)
            } else {
                failures.put(work.key, SystemClock.elapsedRealtime() + retryMs)
            }
            current
        }
        if (subscribers.isEmpty() || closed) return
        mainHandler.post {
            if (!closed) {
                subscribers.forEach { subscriber ->
                    val view = subscriber.view.get() ?: return@forEach
                    val target = targets[view]
                    if (target?.id == subscriber.id && target.key == work.key) {
                        targets.remove(view)
                        if (bitmap != null) view.setImageBitmap(bitmap)
                    }
                }
            }
        }
    }

    @Throws(IOException::class)
    private fun download(work: FetchWork): ByteArray? {
        var current = URL(work.key)
        var visitedHttps = current.protocol.equals("https", ignoreCase = true)
        for (redirect in 0..MAX_REDIRECTS) {
            if (work.stopped()) return null
            val connection = current.openConnection() as? HttpURLConnection ?: return null
            work.connection.set(connection)
            try {
                if (work.stopped()) return null
                connection.instanceFollowRedirects = false
                connection.connectTimeout = CONNECT_TIMEOUT_MS
                connection.readTimeout = READ_TIMEOUT_MS
                connection.useCaches = false
                connection.setRequestProperty("Accept", "image/*")
                val status = connection.responseCode
                if (status in REDIRECT_CODES) {
                    if (redirect == MAX_REDIRECTS) return null
                    val location = connection.getHeaderField("Location") ?: return null
                    if (location.length > MAX_URL_LENGTH) return null
                    val next = normalizeUrl(URL(current, location).toExternalForm()) ?: return null
                    val nextUrl = URL(next)
                    val nextIsHttps = nextUrl.protocol.equals("https", ignoreCase = true)
                    if (visitedHttps && !nextIsHttps) return null
                    visitedHttps = visitedHttps || nextIsHttps
                    current = nextUrl
                    continue
                }
                if (status !in 200..299) return null
                val length = connection.contentLengthLong
                if (length == 0L || length > MAX_PAYLOAD_BYTES) return null
                return connection.inputStream.use { input ->
                    readBounded(input, work, length.takeIf { it > 0 }?.toInt() ?: READ_BUFFER_BYTES)
                }
            } finally {
                work.connection.compareAndSet(connection, null)
                disconnect(connection)
            }
        }
        return null
    }

    private fun decode(bytes: ByteArray): Bitmap? {
        if (bytes.isEmpty() || bytes.size > MAX_PAYLOAD_BYTES) return null
        try {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
            val width = bounds.outWidth
            val height = bounds.outHeight
            if (width <= 0 || height <= 0 || width > MAX_SOURCE_EDGE || height > MAX_SOURCE_EDGE) {
                return null
            }
            if (width.toLong() * height > MAX_SOURCE_PIXELS) return null

            val fitRatio = max(width.toDouble() / LOGO_WIDTH, height.toDouble() / LOGO_HEIGHT)
            var sample = 1
            while (sample * 2 <= fitRatio) sample *= 2
            val options = BitmapFactory.Options().apply {
                inSampleSize = sample
                inPreferredConfig = Bitmap.Config.ARGB_8888
                inScaled = false
            }
            val decoded = BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options) ?: return null
            if (decoded.width <= LOGO_WIDTH && decoded.height <= LOGO_HEIGHT) return decoded
            val scale = minOf(
                LOGO_WIDTH.toDouble() / decoded.width,
                LOGO_HEIGHT.toDouble() / decoded.height,
            )
            val scaled = Bitmap.createScaledBitmap(
                decoded,
                max(1, (decoded.width * scale).roundToInt()),
                max(1, (decoded.height * scale).roundToInt()),
                true,
            )
            if (scaled !== decoded) decoded.recycle()
            return scaled
        } catch (_: RuntimeException) {
            return null
        } catch (_: OutOfMemoryError) {
            // Even a bounded image can fail to allocate when the device is under pressure.
            return null
        }
    }

    @Throws(IOException::class)
    private fun readBounded(input: InputStream, work: FetchWork, expectedSize: Int): ByteArray? {
        val output = ByteArrayOutputStream(expectedSize.coerceIn(READ_BUFFER_BYTES, MAX_PAYLOAD_BYTES))
        val buffer = ByteArray(READ_BUFFER_BYTES)
        var total = 0
        while (!work.stopped()) {
            val read = input.read(buffer)
            if (read == -1) return output.toByteArray().takeIf { it.isNotEmpty() }
            if (read > MAX_PAYLOAD_BYTES - total) return null
            output.write(buffer, 0, read)
            total += read
        }
        return null
    }

    private fun readDisk(work: FetchWork): ByteArray? = synchronized(DISK_LOCK) {
        if (work.stopped() || !prepareDiskLocked()) return@synchronized null
        val file = diskFile(work.key)
        try {
            if (!file.isFile) return@synchronized null
            val length = file.length()
            if (length <= 0 || length > MAX_PAYLOAD_BYTES) {
                file.delete()
                return@synchronized null
            }
            val bytes = FileInputStream(file).buffered().use {
                readBounded(it, work, length.toInt())
            }
            if (bytes != null) file.setLastModified(System.currentTimeMillis())
            bytes
        } catch (_: IOException) {
            safeDelete(file)
            null
        } catch (_: SecurityException) {
            null
        }
    }

    private fun writeDisk(work: FetchWork, bytes: ByteArray) {
        if (bytes.isEmpty() || bytes.size > MAX_PAYLOAD_BYTES || work.stopped()) return
        synchronized(DISK_LOCK) {
            if (work.stopped() || !prepareDiskLocked()) return@synchronized
            var temporary: File? = null
            try {
                val destination = diskFile(work.key)
                if (destination.isFile && destination.length() in 1..MAX_PAYLOAD_BYTES.toLong()) {
                    destination.setLastModified(System.currentTimeMillis())
                    return@synchronized
                }
                safeDelete(destination)
                val outputFile = File.createTempFile("logo-", ".tmp", diskDirectory)
                temporary = outputFile
                FileOutputStream(outputFile).use { output ->
                    output.write(bytes)
                    output.flush()
                }
                if (work.stopped()) return@synchronized
                // Same-directory rename publishes a complete file; readers never see a partial write.
                if (outputFile.renameTo(destination)) trimDiskLocked()
            } catch (_: IOException) {
                // A full or unavailable cache must not prevent the decoded logo being displayed.
            } catch (_: SecurityException) {
                // Disk caching is optional.
            } finally {
                temporary?.let(::safeDelete)
            }
        }
    }

    private fun removeDisk(key: String) {
        synchronized(DISK_LOCK) { safeDelete(diskFile(key)) }
    }

    private fun prepareDiskLocked(): Boolean {
        return try {
            if (!diskDirectory.isDirectory && !diskDirectory.mkdirs()) return false
            if (!diskInitialized) {
                diskDirectory.listFiles()?.forEach {
                    if (it.isFile && it.name.endsWith(".tmp")) safeDelete(it)
                }
                trimDiskLocked()
                diskInitialized = true
            }
            true
        } catch (_: SecurityException) {
            false
        }
    }

    private fun trimDiskLocked() {
        val files = diskDirectory.listFiles()?.filter { it.isFile && it.name.endsWith(".logo") }
            ?.sortedBy { it.lastModified() } ?: return
        var total = files.sumOf { it.length() }
        var count = files.size
        for (file in files) {
            val length = file.length()
            if (total <= DISK_BYTES && count <= MAX_DISK_ENTRIES && length in 1..MAX_PAYLOAD_BYTES.toLong()) {
                continue
            }
            if (file.delete()) {
                total -= length
                count--
            }
        }
    }

    private fun diskFile(key: String): File {
        val digest = MessageDigest.getInstance("SHA-256").digest(key.toByteArray(Charsets.UTF_8))
        val name = buildString(digest.size * 2) {
            digest.forEach { byte ->
                append(HEX[(byte.toInt() ushr 4) and 15])
                append(HEX[byte.toInt() and 15])
            }
        }
        return File(diskDirectory, "$name.logo")
    }

    private fun normalizeUrl(raw: String?): String? {
        val value = raw?.trim()?.takeIf { it.isNotEmpty() && it.length <= MAX_URL_LENGTH } ?: return null
        return try {
            val uri = URI(value).normalize()
            val scheme = uri.scheme?.lowercase(Locale.ROOT)
            if ((scheme != "http" && scheme != "https") || uri.isOpaque ||
                uri.host.isNullOrBlank() || uri.rawUserInfo != null ||
                uri.port < -1 || uri.port == 0 || uri.port > 65535
            ) {
                null
            } else {
                uri.toASCIIString().substringBefore('#').takeIf { it.length <= MAX_URL_LENGTH }
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun requireMainThread() {
        check(Looper.myLooper() == Looper.getMainLooper()) {
            "LogoLoader.load() and clear() must be called on the main thread"
        }
    }

    private fun disconnect(connection: HttpURLConnection?) {
        try {
            connection?.disconnect()
        } catch (_: RuntimeException) {
            // Some HTTP implementations can throw while an interrupted connection is closed.
        }
    }

    private fun safeDelete(file: File) {
        try {
            file.delete()
        } catch (_: SecurityException) {
            // Cache cleanup is best effort.
        }
    }

    private data class Target(val id: Long, val key: String)
    private data class Subscriber(val id: Long, val view: WeakReference<ImageView>)

    private companion object {
        const val WORKER_COUNT = 2
        const val MAX_QUEUED_REQUESTS = 24
        const val MAX_SUBSCRIBERS_PER_REQUEST = 96
        const val MEMORY_BYTES = 4 * 1024 * 1024
        const val DISK_BYTES = 24L * 1024 * 1024
        const val MAX_DISK_ENTRIES = 192
        const val MAX_FAILURE_ENTRIES = 128
        const val MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
        const val MAX_SOURCE_EDGE = 8192
        const val MAX_SOURCE_PIXELS = 16L * 1024 * 1024
        const val MAX_URL_LENGTH = 4096
        const val LOGO_WIDTH = 160
        const val LOGO_HEIGHT = 100
        const val CONNECT_TIMEOUT_MS = 5000
        const val READ_TIMEOUT_MS = 5000
        const val MAX_REQUEST_MS = 15_000L
        const val MAX_REDIRECTS = 4
        const val READ_BUFFER_BYTES = 8192
        const val FAILURE_RETRY_MS = 60_000L
        const val OVERLOAD_RETRY_MS = 1500L
        const val HEX = "0123456789abcdef"
        val REDIRECT_CODES = setOf(301, 302, 303, 307, 308)
        val DISK_LOCK = Any()
    }
}
