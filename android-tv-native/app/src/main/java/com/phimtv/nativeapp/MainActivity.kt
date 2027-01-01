package com.phimtv.nativeapp

import android.app.ActivityManager
import android.content.ActivityNotFoundException
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.Editable
import android.text.TextWatcher
import android.view.KeyEvent
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.PlayerView
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.GridLayoutManager
import androidx.recyclerview.widget.RecyclerView
import androidx.constraintlayout.widget.ConstraintLayout
import com.phimtv.nativeapp.data.Channel
import com.phimtv.nativeapp.data.ChannelAvailabilityStore
import com.phimtv.nativeapp.data.FavoritesStore
import com.phimtv.nativeapp.data.PlaylistStore
import com.phimtv.nativeapp.ui.ChannelAdapter
import com.phimtv.nativeapp.ui.LogoLoader
import com.phimtv.nativeapp.ui.RemotePlayerView
import java.util.concurrent.Executors
import java.text.DateFormat
import java.util.Date
import java.net.SocketTimeoutException
import kotlin.math.max
import kotlin.math.roundToInt

/** A single native surface, virtualized channel rows, and no WebView or loopback proxy. */
@UnstableApi
class MainActivity : ComponentActivity() {
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val catalogWorker = Executors.newSingleThreadExecutor()
    private lateinit var store: PlaylistStore
    private lateinit var availability: ChannelAvailabilityStore
    private lateinit var favorites: FavoritesStore
    private lateinit var logos: LogoLoader
    private lateinit var adapter: ChannelAdapter
    private lateinit var list: RecyclerView
    private lateinit var playerView: PlayerView
    private lateinit var status: TextView
    private lateinit var hint: TextView
    private lateinit var title: TextView
    private lateinit var count: TextView
    private lateinit var groups: Spinner
    private lateinit var search: EditText
    private lateinit var quality: Spinner
    private lateinit var sourceType: Spinner
    private lateinit var retry: Button
    private lateinit var fullscreenButton: Button
    private var channels = emptyList<Channel>()
    private var selected: Channel? = null
    private var player: ExoPlayer? = null
    private var foreground = false
    private var fullscreen = false
    private var resumePlayback = true
    private var resumePosition = 0L
    private var savedChannelId: String? = null
    private var firstFrameMs: Long? = null
    private var tuneStarted = 0L
    private var loadGeneration = 0
    private var filterGeneration = 0
    private var refreshing = false
    private var favoritesOnly = false
    private var advancedVisible = false
    private var browsing = true
    private var previewChannel: Channel? = null
    private var connectionTimeout: Runnable? = null
    private val dailyRefresh = object : Runnable {
        override fun run() {
            if (!foreground || catalogWorker.isShutdown) return
            catalogWorker.execute {
                val due = runCatching { store.isRefreshDue() }.getOrDefault(false)
                main.post { if (foreground && due && !isDestroyed) refreshPlaylist(automatic = true) }
            }
            filterChannels()
            main.postDelayed(this, 60 * 60 * 1000L)
        }
    }

    private val importPlaylist = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) loadPlaylist(imported = true) { store.import(uri) }
    }

    private val updateStats = object : Runnable {
        override fun run() {
            val current = player
            if (current != null && current.playerError == null && current.playbackState == Player.STATE_READY) {
                val format = current.videoFormat
                val size = if (format != null && format.width > 0) {
                    getString(R.string.stats_size, format.width, format.height)
                } else ""
                val frame = firstFrameMs?.let { getString(R.string.stats_first_frame, it) } ?: ""
                status.text = getString(R.string.playback_stats, size, current.totalBufferedDuration / 1000, frame)
            }
            if (foreground) main.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        hideSystemBars()
        savedChannelId = savedInstanceState?.getString("channel")
        resumePlayback = savedInstanceState?.getBoolean("play", true) ?: true
        resumePosition = savedInstanceState?.getLong("position", 0) ?: 0
        store = PlaylistStore(applicationContext)
        availability = ChannelAvailabilityStore(applicationContext)
        favorites = FavoritesStore(applicationContext)
        favoritesOnly = savedInstanceState?.getBoolean("favoritesOnly", false) ?: false
        logos = LogoLoader(applicationContext)
        list = findViewById(R.id.channels)
        playerView = findViewById(R.id.player_view)
        (playerView as RemotePlayerView).navigateLeft = {
            if (!fullscreen && !browsing) { focusSelectedRow(); true } else false
        }
        status = findViewById(R.id.player_status)
        hint = findViewById(R.id.player_hint)
        title = findViewById(R.id.now_playing)
        count = findViewById(R.id.channel_count)
        groups = findViewById(R.id.group_filter)
        search = findViewById(R.id.search)
        quality = findViewById(R.id.quality)
        sourceType = findViewById(R.id.source_type)
        retry = findViewById(R.id.retry)
        fullscreenButton = findViewById(R.id.fullscreen)
        adapter = ChannelAdapter(logos, ::selectChannel,
            { playerView.requestFocus(); playerView.showController() }, ::previewChannel)
        list.layoutManager = LinearLayoutManager(this)
        list.adapter = adapter
        list.itemAnimator = null
        list.setHasFixedSize(true)
        // Keep image prefetch bounded to visible rows on low-memory boxes.
        (list.layoutManager as LinearLayoutManager).isItemPrefetchEnabled = false
        findViewById<Button>(R.id.import_playlist).setOnClickListener {
            try {
                importPlaylist.launch(arrayOf("*/*"))
            } catch (_: ActivityNotFoundException) {
                Toast.makeText(this, R.string.file_picker_missing, Toast.LENGTH_LONG).show()
            }
        }
        findViewById<Button>(R.id.restore).setOnClickListener { loadPlaylist(refreshWhenOnline = true) { store.restore() } }
        findViewById<Button>(R.id.refresh_playlist).setOnClickListener { refreshPlaylist() }
        retry.setOnClickListener { selected?.let { startPlayer(it, reset = true) } }
        fullscreenButton.setOnClickListener { setFullscreen(!fullscreen) }
        findViewById<ImageButton>(R.id.options).setOnClickListener { setAdvanced(!advancedVisible) }
        findViewById<ImageButton>(R.id.browse_options).setOnClickListener { setAdvanced(!advancedVisible) }
        findViewById<Button>(R.id.browse_watch).setOnClickListener { previewChannel?.let(::selectChannel) }
        findViewById<ImageButton>(R.id.favorite_filter).setOnClickListener {
            favoritesOnly = !favoritesOnly
            updateFavoriteUi()
            filterChannels()
        }
        findViewById<ImageButton>(R.id.favorite_channel).setOnClickListener {
            selected?.let { channel ->
                val added = favorites.toggle(channel)
                updateFavoriteUi()
                Toast.makeText(this, if (added) R.string.favorite_added else R.string.favorite_removed, Toast.LENGTH_SHORT).show()
                if (favoritesOnly) filterChannels()
            }
        }
        updateFavoriteUi()
        findViewById<Button>(R.id.browse_home).setOnClickListener {
            if (fullscreen) setFullscreen(false)
            setBrowsing(true)
            focusSelectedRow()
        }
        setBrowsing(true)
        quality.adapter = spinnerAdapter(listOf(getString(R.string.quality_auto), getString(R.string.quality_hd), getString(R.string.quality_fullhd)))
        quality.setSelection(savedInstanceState?.getInt("quality", 2) ?: 2)
        quality.onItemSelectedListener = onSelected { applyQuality() }
        sourceType.adapter = spinnerAdapter(listOf(getString(R.string.source_auto), getString(R.string.source_hls), getString(R.string.source_dash)))
        sourceType.setSelection(savedInstanceState?.getInt("sourceType", 0) ?: 0)
        sourceType.onItemSelectedListener = onSelected {
            selected?.let { if (player != null) startPlayer(it, reset = true) }
        }
        groups.onItemSelectedListener = onSelected { filterChannels() }
        search.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) { filterChannels() }
            override fun afterTextChanged(s: Editable?) = Unit
        })
        search.setOnEditorActionListener { _, _, _ -> focusSelectedRow(); true }
        playerView.setOnKeyListener { _, code, event ->
            if (!fullscreen && code == KeyEvent.KEYCODE_DPAD_LEFT && event.action == KeyEvent.ACTION_DOWN) {
                focusSelectedRow()
                true
            } else false
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    fullscreen -> { setFullscreen(false); focusSelectedRow() }
                    advancedVisible -> setAdvanced(false)
                    search.text.isNotEmpty() -> search.text.clear()
                    !browsing -> { setBrowsing(true); focusSelectedRow() }
                    !list.hasFocus() && adapter.itemCount > 0 -> focusSelectedRow()
                    else -> finish()
                }
            }
        })
        loadPlaylist(refreshWhenOnline = true) { store.load() }
    }

    private fun spinnerAdapter(items: List<String>) = ArrayAdapter(this, R.layout.spinner_item, items).apply {
        setDropDownViewResource(R.layout.spinner_dropdown_item)
    }

    private fun setAdvanced(visible: Boolean) {
        advancedVisible = visible
        findViewById<View>(R.id.advanced_controls).visibility = if (visible && !fullscreen) View.VISIBLE else View.GONE
        findViewById<View>(R.id.options).isActivated = visible
        if (visible) findViewById<View>(R.id.import_playlist).requestFocus()
        else findViewById<View>(if (browsing) R.id.browse_options else R.id.options).requestFocus()
    }

    private fun previewChannel(channel: Channel) {
        previewChannel = channel
        findViewById<TextView>(R.id.browse_title).text = channel.name
        findViewById<TextView>(R.id.browse_description).text = channel.group
    }

    private fun setBrowsing(enabled: Boolean) {
        browsing = enabled
        if (enabled && player != null) releasePlayer()
        findViewById<View>(R.id.viewing_area).visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.browse_hero).visibility = if (enabled) View.VISIBLE else View.GONE
        findViewById<View>(R.id.browse_home).isActivated = enabled
        findViewById<TextView>(R.id.remote_guide).setText(if (enabled) R.string.remote_browse_guide else R.string.remote_guide)
        findViewById<View>(R.id.refresh_playlist).nextFocusDownId = if (enabled) R.id.browse_watch else R.id.player_view
        val density = resources.displayMetrics.density
        val fontScale = resources.configuration.fontScale
        findViewById<View>(R.id.browse_hero).apply {
            layoutParams = layoutParams.apply { height = ((128 + max(0f, fontScale - 1f) * 108) * density).roundToInt() }
        }
        val sidebar = findViewById<View>(R.id.sidebar)
        val parameters = sidebar.layoutParams as ConstraintLayout.LayoutParams
        parameters.width = if (enabled) 0 else resources.getDimensionPixelSize(R.dimen.channel_column_width)
        parameters.endToEnd = if (enabled) ConstraintLayout.LayoutParams.PARENT_ID else ConstraintLayout.LayoutParams.UNSET
        sidebar.layoutParams = parameters
        val filters = findViewById<LinearLayout>(R.id.library_filters)
        filters.orientation = if (enabled) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
        for (id in listOf(R.id.library_heading, R.id.library_search)) {
            val child = findViewById<View>(id)
            val lp = child.layoutParams as LinearLayout.LayoutParams
            lp.width = if (enabled) 0 else LinearLayout.LayoutParams.MATCH_PARENT
            lp.weight = if (enabled) 1f else 0f
            lp.height = (max(48f, 48 * fontScale) * density).roundToInt()
            lp.topMargin = if (!enabled && id == R.id.library_search) (12 * resources.displayMetrics.density).toInt() else 0
            lp.bottomMargin = (12 * resources.displayMetrics.density).toInt()
            lp.marginEnd = if (enabled && id == R.id.library_heading) (16 * resources.displayMetrics.density).toInt() else 0
            child.layoutParams = lp
        }
        adapter.gridMode = enabled
        list.layoutManager = if (enabled) GridLayoutManager(this, 6) else LinearLayoutManager(this)
        (list.layoutManager as LinearLayoutManager).isItemPrefetchEnabled = false
        list.nextFocusRightId = if (enabled) View.NO_ID else R.id.player_view
    }

    private fun updateFavoriteUi() {
        val channel = selected
        val saved = channel != null && FavoritesStore.key(channel) in favorites.keys()
        findViewById<ImageButton>(R.id.favorite_channel).apply {
            isEnabled = channel != null
            isActivated = saved
            contentDescription = getString(if (saved) R.string.remove_favorite else R.string.add_favorite)
        }
        findViewById<ImageButton>(R.id.favorite_filter).apply {
            isActivated = favoritesOnly
            contentDescription = getString(if (favoritesOnly) R.string.show_all_channels else R.string.show_favorites)
        }
        findViewById<TextView>(R.id.library_title).setText(if (favoritesOnly) R.string.favorite_library else R.string.channel_library)
    }

    private fun updateCatalogLabel() {
        if (catalogWorker.isShutdown) return
        catalogWorker.execute {
            val imported = runCatching { store.hasImportedPlaylist() }.getOrDefault(false)
            val updatedAt = runCatching { store.lastSuccessfulUpdateMillis() }.getOrNull()
            main.post {
                if (isDestroyed) return@post
                findViewById<TextView>(R.id.catalog_status).text = when {
                    imported -> getString(R.string.catalog_imported)
                    updatedAt != null -> getString(R.string.catalog_updated_at, DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(updatedAt)))
                    else -> getString(R.string.catalog_cached)
                }
            }
        }
    }

    private fun onSelected(action: () -> Unit) = object : AdapterView.OnItemSelectedListener {
        override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) = action()
        override fun onNothingSelected(parent: AdapterView<*>?) = Unit
    }

    private fun loadPlaylist(imported: Boolean = false, refreshWhenOnline: Boolean = false, loader: () -> List<Channel>) {
        val generation = ++loadGeneration
        count.setText(R.string.loading_playlist)
        catalogWorker.execute {
            val result = runCatching(loader)
            val shouldRefresh = refreshWhenOnline && runCatching { store.isRefreshDue() }.getOrDefault(false)
            main.post {
                if (isDestroyed || generation != loadGeneration) return@post
                result.onSuccess { loaded ->
                    if (loaded.isEmpty()) {
                        Toast.makeText(this, R.string.empty_playlist, Toast.LENGTH_LONG).show()
                    }
                    showPlaylist(loaded)
                    if (imported) Toast.makeText(this, R.string.playlist_imported, Toast.LENGTH_SHORT).show()
                    if (shouldRefresh && hasInternetConnection()) refreshPlaylist(automatic = true)
                }.onFailure {
                    count.text = getString(R.string.channel_count, adapter.itemCount, channels.size)
                    Toast.makeText(this, R.string.import_error, Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun showPlaylist(loaded: List<Channel>) {
        val initialLoad = channels.isEmpty()
        val previousGroup = if (groups.selectedItemPosition > 0) groups.selectedItem?.toString() else null
        channels = loaded
        val groupNames = listOf(getString(R.string.all_groups)) + loaded.map { it.group }.distinct().sorted()
        groups.adapter = spinnerAdapter(groupNames)
        groups.setSelection(groupNames.indexOf(previousGroup).coerceAtLeast(0))
        val previous = selected?.id ?: savedChannelId
        // Keep healthy playback across a background refresh. A failed selection
        // must adopt its replacement URL rather than retrying the expired one.
        val replacement = loaded.firstOrNull { it.id == previous } ?: selected?.let { old ->
            if (player?.playbackState in listOf(Player.STATE_READY, Player.STATE_BUFFERING) && player?.playerError == null) old
            else loaded.firstOrNull { it.name == old.name && it.group == old.group }
        }
        if (selected != null && replacement != selected) releasePlayer()
        selected = replacement
        adapter.selectedId = replacement?.id
        if (replacement == null) {
            title.setText(R.string.pick_channel)
            hint.visibility = View.VISIBLE
            findViewById<View>(R.id.welcome_panel).visibility = View.VISIBLE
            hint.setText(R.string.start_hint)
            status.setText(R.string.idle_status)
            playerView.setCustomErrorMessage(null)
            retry.visibility = View.GONE
        } else if (foreground && !browsing && player == null) startPlayer(replacement, reset = false)
        savedChannelId = null
        updateFavoriteUi()
        updateCatalogLabel()
        filterChannels(focus = initialLoad)
    }

    private fun hasInternetConnection(): Boolean {
        val connectivity = getSystemService(ConnectivityManager::class.java)
        val network = connectivity.activeNetwork ?: return false
        return connectivity.getNetworkCapabilities(network)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
    }

    private fun refreshPlaylist(automatic: Boolean = false) {
        if (refreshing || catalogWorker.isShutdown) return
        if (!hasInternetConnection()) {
            if (!automatic) Toast.makeText(this, R.string.refresh_offline, Toast.LENGTH_LONG).show()
            return
        }
        val generation = loadGeneration
        refreshing = true
        val button = findViewById<Button>(R.id.refresh_playlist)
        button.isEnabled = false
        button.setText(R.string.refreshing_playlist)
        catalogWorker.execute {
            val importedIsActive = store.hasImportedPlaylist()
            val result = runCatching { if (importedIsActive) emptyList() else store.refresh() }
            main.post {
                refreshing = false
                if (isDestroyed) return@post
                button.isEnabled = true
                button.setText(R.string.refresh_playlist)
                if (generation != loadGeneration) return@post
                if (importedIsActive) {
                    if (!automatic) Toast.makeText(this, R.string.refresh_import_active, Toast.LENGTH_LONG).show()
                    return@post
                }
                result.onSuccess { updated ->
                    if (updated.isNotEmpty()) showPlaylist(updated)
                    if (!automatic) Toast.makeText(this, R.string.playlist_updated, Toast.LENGTH_SHORT).show()
                }.onFailure {
                    if (!automatic) Toast.makeText(this, R.string.refresh_error, Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun filterChannels(focus: Boolean = false) {
        if (isDestroyed || worker.isShutdown) return
        val generation = ++filterGeneration
        val snapshot = channels
        val query = search.text.toString().trim()
        val group = if (groups.selectedItemPosition > 0) groups.selectedItem?.toString() else null
        val onlySaved = favoritesOnly
        val favoriteKeys = favorites.keys()
        worker.execute {
            val available = runCatching { availability.visibleChannels(snapshot) }.getOrDefault(snapshot)
                .filter { it.unsupportedReason == null }
            val filtered = available.filter {
                (group == null || it.group == group) && it.name.contains(query, ignoreCase = true) &&
                    (!onlySaved || FavoritesStore.key(it) in favoriteKeys)
            }
            main.post {
                if (isDestroyed || generation != filterGeneration) return@post
                val rowsHadFocus = list.hasFocus()
                adapter.submitList(filtered) {
                    findViewById<View>(R.id.browse_watch).isEnabled = filtered.isNotEmpty()
                    if (previewChannel?.id !in filtered.map { it.id }) {
                        previewChannel = filtered.firstOrNull()
                        previewChannel?.let(::previewChannel)
                    }
                    if (filtered.isEmpty()) {
                        previewChannel = null
                        findViewById<TextView>(R.id.browse_title).setText(R.string.pick_channel)
                        findViewById<TextView>(R.id.browse_description).setText(R.string.no_matches)
                    }
                    if (focus) focusSelectedRow()
                    else if (rowsHadFocus && filtered.isEmpty()) search.requestFocus()
                }
                findViewById<TextView>(R.id.empty_channels).apply {
                    visibility = if (filtered.isEmpty()) View.VISIBLE else View.GONE
                    setText(if (onlySaved && query.isEmpty()) R.string.no_favorites else R.string.no_matches)
                }
                count.text = if (filtered.isEmpty()) getString(R.string.no_matches)
                    else getString(R.string.channel_count, filtered.size, available.size)
            }
        }
    }

    private fun focusSelectedRow() {
        if (adapter.itemCount == 0) { search.requestFocus(); return }
        val position = adapter.currentList.indexOfFirst { it.id == selected?.id }.coerceAtLeast(0)
        list.scrollToPosition(position)
        list.post { list.findViewHolderForAdapterPosition(position)?.itemView?.requestFocus() ?: list.requestFocus() }
    }

    private fun selectChannel(channel: Channel) {
        if (channel.unsupportedReason != null) {
            Toast.makeText(this, R.string.unsupported_stream, Toast.LENGTH_LONG).show()
            return
        }
        if (browsing) setBrowsing(false)
        if (channel.id == selected?.id && player?.playerError == null &&
            player?.playbackState in listOf(Player.STATE_READY, Player.STATE_BUFFERING)) return
        releasePlayer()
        selected = channel
        adapter.selectedId = channel.id
        resumePlayback = true
        resumePosition = 0
        updateFavoriteUi()
        if (foreground) startPlayer(channel, reset = true)
    }

    private fun startPlayer(channel: Channel, reset: Boolean, fallbackAttempt: Int = 0) {
        if (!foreground || channel.unsupportedReason != null) return
        releasePlayer(saveState = !reset)
        if (reset) { resumePosition = 0; resumePlayback = true }
        title.text = channel.name
        hint.visibility = View.GONE
        findViewById<View>(R.id.welcome_panel).visibility = View.GONE
        findViewById<TextView>(R.id.playback_badge).setText(R.string.player_connecting)
        retry.visibility = View.GONE
        playerView.setCustomErrorMessage(null)
        status.setText(R.string.loading_stream)
        firstFrameMs = null
        tuneStarted = SystemClock.elapsedRealtime()
        val http = DefaultHttpDataSource.Factory()
            .setUserAgent(channel.headers["User-Agent"] ?: "PhimTVNative/0.1")
            .setDefaultRequestProperties(channel.headers)
            .setConnectTimeoutMs(10_000).setReadTimeoutMs(10_000)
            .setAllowCrossProtocolRedirects(false)
        val dataSource = DefaultDataSource.Factory(this, http)
        val lowMemory = getSystemService(ActivityManager::class.java).let { it.isLowRamDevice || it.memoryClass <= 128 }
        val loadControl = DefaultLoadControl.Builder()
            .setBufferDurationsMs(5_000, 20_000, 1_000, 2_000)
            .setTargetBufferBytes(if (lowMemory) 8 * 1024 * 1024 else 24 * 1024 * 1024)
            .setPrioritizeTimeOverSizeThresholds(false).build()
        val current = ExoPlayer.Builder(this)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dataSource))
            .setLoadControl(loadControl).build()
        player = current
        current.setAudioAttributes(AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(), true)
        current.setHandleAudioBecomingNoisy(true)
        current.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(playbackState: Int) {
                if (player !== current) return
                if (playbackState == Player.STATE_BUFFERING) {
                    status.setText(R.string.loading_stream)
                    scheduleConnectionTimeout(current)
                } else {
                    connectionTimeout?.let { main.removeCallbacks(it) }
                    if (playbackState == Player.STATE_READY) findViewById<TextView>(R.id.playback_badge).setText(R.string.player_live)
                }
                if (playbackState == Player.STATE_ENDED) {
                    findViewById<TextView>(R.id.playback_badge).setText(R.string.player_ready)
                    status.setText(R.string.stream_ended)
                    retry.visibility = View.VISIBLE
                }
            }
            override fun onIsPlayingChanged(isPlaying: Boolean) { playerView.keepScreenOn = isPlaying }
            override fun onRenderedFirstFrame() {
                if (player === current && firstFrameMs == null) {
                    firstFrameMs = SystemClock.elapsedRealtime() - tuneStarted
                    worker.execute { runCatching { availability.recordSuccess(channel) } }
                }
            }
            override fun onPlayerError(error: PlaybackException) {
                if (player !== current) return
                // The URI-based Auto source starts with progressive for .php or
                // extensionless URLs. Retry only a proven format mismatch, never
                // HTTP authorization, TLS, timeout or decoder failures.
                val unknownFormat = Util.inferContentType(Uri.parse(channel.streamUrl)) == C.CONTENT_TYPE_OTHER
                val tryNextFormat = sourceType.selectedItemPosition == 0 && unknownFormat && when (fallbackAttempt) {
                    0 -> error.errorCode == PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED
                    1 -> error.errorCode == PlaybackException.ERROR_CODE_PARSING_MANIFEST_MALFORMED ||
                        error.errorCode == PlaybackException.ERROR_CODE_PARSING_MANIFEST_UNSUPPORTED
                    else -> false
                }
                if (tryNextFormat) {
                    main.post {
                        if (foreground && player === current && selected?.id == channel.id) {
                            startPlayer(channel, reset = true, fallbackAttempt = fallbackAttempt + 1)
                        }
                    }
                    return
                }
                // Do not expose source URLs, query tokens or raw server responses in the UI/logs.
                connectionTimeout?.let { main.removeCallbacks(it) }
                findViewById<TextView>(R.id.playback_badge).setText(R.string.player_problem)
                observePlaybackFailure(channel, error)
                val message = PlaybackDiagnostics.describe(error)
                status.text = message
                playerView.setCustomErrorMessage(message)
                retry.visibility = View.VISIBLE
                playerView.keepScreenOn = false
            }
        })
        playerView.player = current
        applyQuality()
        val item = MediaItem.Builder().setUri(channel.streamUrl).setMediaId(channel.id)
        when (sourceType.selectedItemPosition) {
            1 -> item.setMimeType(MimeTypes.APPLICATION_M3U8)
            2 -> item.setMimeType(MimeTypes.APPLICATION_MPD)
            else -> when (fallbackAttempt) {
                1 -> item.setMimeType(MimeTypes.APPLICATION_M3U8)
                2 -> item.setMimeType(MimeTypes.APPLICATION_MPD)
            }
        }
        current.setMediaItem(item.build())
        if (resumePosition > 0) current.seekTo(resumePosition)
        current.playWhenReady = resumePlayback
        current.prepare()
    }

    private fun scheduleConnectionTimeout(current: ExoPlayer) {
        connectionTimeout?.let { main.removeCallbacks(it) }
        connectionTimeout = Runnable {
            if (!foreground || player !== current || current.playbackState != Player.STATE_BUFFERING) return@Runnable
            current.stop()
            status.setText(R.string.connection_timeout)
            playerView.setCustomErrorMessage(getString(R.string.connection_timeout))
            retry.visibility = View.VISIBLE
            findViewById<TextView>(R.id.playback_badge).setText(R.string.player_problem)
        }.also { main.postDelayed(it, 25_000L) }
    }

    private fun observePlaybackFailure(channel: Channel, error: PlaybackException) {
        if (!hasInternetConnection() || worker.isShutdown) return
        val causes = generateSequence<Throwable>(error) { it.cause }.take(12).toList()
        val httpStatus = causes.filterIsInstance<HttpDataSource.InvalidResponseCodeException>().firstOrNull()?.responseCode
        val decisive = httpStatus == 404 || httpStatus == 410
        val transient = httpStatus in listOf(401, 403, 408, 429) || (httpStatus != null && httpStatus >= 500) ||
            causes.any { it is SocketTimeoutException }
        if (!decisive && !transient) return
        worker.execute {
            val hidden = runCatching { availability.recordFailure(channel, decisive) }.getOrDefault(false)
            main.post {
                if (isDestroyed) return@post
                if (hidden) {
                    filterChannels()
                    Toast.makeText(this, R.string.channel_hidden, Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun applyQuality() {
        val current = player ?: return
        val builder = current.trackSelectionParameters.buildUpon().clearVideoSizeConstraints()
        when (quality.selectedItemPosition) {
            1 -> builder.setMaxVideoSize(1280, 720)
            2 -> builder.setMaxVideoSize(1920, 1080)
        }
        current.trackSelectionParameters = builder.build()
    }

    private fun releasePlayer(saveState: Boolean = true) {
        connectionTimeout?.let { main.removeCallbacks(it) }
        connectionTimeout = null
        player?.let {
            if (saveState) {
                resumePlayback = it.playWhenReady
                resumePosition = if (it.isCurrentMediaItemLive) 0 else it.currentPosition
            }
            playerView.player = null
            player = null
            it.release()
        }
        if (::playerView.isInitialized) playerView.keepScreenOn = false
    }

    private fun setFullscreen(enabled: Boolean) {
        if (enabled && browsing) setBrowsing(false)
        fullscreen = enabled
        findViewById<View>(R.id.sidebar).visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.header).visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.now_header).visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.footer).visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.advanced_controls).visibility = if (!enabled && advancedVisible) View.VISIBLE else View.GONE
        status.visibility = if (enabled) View.GONE else View.VISIBLE
        findViewById<View>(R.id.playback_controls).visibility = if (enabled) View.GONE else View.VISIBLE
        val padding = if (enabled) 0 else resources.getDimensionPixelSize(R.dimen.screen_padding)
        findViewById<View>(R.id.root).setPadding(padding, padding, padding, padding)
        fullscreenButton.setText(if (enabled) R.string.exit_fullscreen else R.string.fullscreen)
        if (enabled) { playerView.requestFocus(); playerView.showController() }
        hideSystemBars()
    }

    private fun hideSystemBars() {
        WindowCompat.getInsetsController(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
    }

    override fun onStart() {
        super.onStart()
        foreground = true
        selected?.let { if (!browsing && player == null) startPlayer(it, reset = false) }
        main.post(updateStats)
        main.post(dailyRefresh)
    }

    override fun onStop() {
        foreground = false
        main.removeCallbacks(updateStats)
        main.removeCallbacks(dailyRefresh)
        releasePlayer()
        super.onStop()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString("channel", selected?.id)
        outState.putBoolean("play", player?.playWhenReady ?: resumePlayback)
        outState.putLong("position", player?.let { if (it.isCurrentMediaItemLive) 0 else it.currentPosition } ?: resumePosition)
        outState.putInt("quality", quality.selectedItemPosition)
        outState.putInt("sourceType", sourceType.selectedItemPosition)
        outState.putBoolean("favoritesOnly", favoritesOnly)
        super.onSaveInstanceState(outState)
    }

    override fun onDestroy() {
        loadGeneration++
        filterGeneration++
        main.removeCallbacksAndMessages(null)
        worker.shutdownNow()
        catalogWorker.shutdownNow()
        list.adapter = null
        logos.close()
        super.onDestroy()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        when (keyCode) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE -> {
                if (event.repeatCount == 0) player?.let { it.playWhenReady = !it.playWhenReady }
                return true
            }
            KeyEvent.KEYCODE_MEDIA_PLAY -> { player?.play(); return true }
            KeyEvent.KEYCODE_MEDIA_PAUSE -> { player?.pause(); return true }
        }
        return super.onKeyDown(keyCode, event)
    }
}
