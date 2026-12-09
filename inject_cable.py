from pathlib import Path

root = Path(".")

# 1. Ensure Media3 & OkHttp dependencies exist in androidApp/build.gradle.kts
gradle_kts = root / "androidApp/build.gradle.kts"
if gradle_kts.exists():
    g_txt = gradle_kts.read_text(encoding="utf-8")
    deps_to_add = []
    if "media3-exoplayer" not in g_txt:
        deps_to_add.extend([
            '    implementation("androidx.media3:media3-exoplayer:1.4.1")',
            '    implementation("androidx.media3:media3-exoplayer-hls:1.4.1")',
            '    implementation("androidx.media3:media3-ui:1.4.1")',
            '    implementation("androidx.media3:media3-datasource-okhttp:1.4.1")',
        ])
    if "com.squareup.okhttp3:okhttp" not in g_txt:
        deps_to_add.append('    implementation("com.squareup.okhttp3:okhttp:4.12.0")')
    if deps_to_add:
        block = "\ndependencies {\n" + "\n".join(deps_to_add) + "\n}\n"
        gradle_kts.write_text(g_txt + block, encoding="utf-8")
        print("Added Media3 & OkHttp dependencies to androidApp/build.gradle.kts")

# 2. Locate AndroidManifest.xml
manifest_candidates = [
    root / "androidApp/src/main/AndroidManifest.xml",
    root / "androidApp/src/androidMain/AndroidManifest.xml",
]
manifest_path = next((p for p in manifest_candidates if p.exists()), None)
if not manifest_path:
    raise FileNotFoundError("Could not find AndroidManifest.xml in androidApp/src")

manifest_txt = manifest_path.read_text(encoding="utf-8")

pkg = "com.cncverse.stremiobridge.android"
for line in manifest_txt.splitlines():
    if "package=" in line:
        pkg = line.split('package="')[1].split('"')[0]
        break

src_base = manifest_path.parent
pkg_dir = src_base / "kotlin" / Path(*pkg.split("."))
if not (src_base / "kotlin").exists() and (src_base / "java").exists():
    pkg_dir = src_base / "java" / Path(*pkg.split("."))
pkg_dir.mkdir(parents=True, exist_ok=True)

# 3. Generate CablePlayerActivity.kt
cable_code = f"""package {pkg}

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.TextUtils
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.AbsListView
import android.widget.ArrayAdapter
import android.widget.BaseAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.trackselection.AdaptiveTrackSelection
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.upstream.DefaultBandwidthMeter
import androidx.media3.ui.PlayerView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.ArrayList
import java.util.HashMap
import java.util.HashSet
import java.util.LinkedHashMap
import java.util.concurrent.TimeUnit

data class CableChannel(
    val number: Int,
    val name: String,
    val group: String,
    val streamApi: String,
    val globalIndex: Int,
    val label: String = "$number   $name"
)

data class StreamCandidate(
    val url: String,
    val headers: HashMap<String, String>,
    val drmLicenseUrl: String = ""
)

data class CatMeta(
    val id: String,
    val name: String,
    val type: String,
    val genres: ArrayList<String>
)

class CablePlayerActivity : Activity() {{

    private val bridgeBase = "http://127.0.0.1:8080"
    private val mainHandler = Handler(Looper.getMainLooper())

    private val okHttp = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .followRedirects(true)
        .followSslRedirects(true)
        .retryOnConnectionFailure(true)
        .build()

    private lateinit var playerView: PlayerView
    private var player: ExoPlayer? = null
    private var activeHeadersSignature: String = ""
    private var activeDrmSignature: String = ""

    private lateinit var drawerOverlay: LinearLayout
    private lateinit var groupListView: ListView
    private lateinit var channelListView: ListView
    private var channelAdapter: BaseAdapter? = null
    private lateinit var infoBanner: TextView
    private lateinit var numPadView: TextView
    private lateinit var centerAlertView: TextView

    private var activeDialog: AlertDialog? = null
    private var lastBackPressMs: Long = 0L

    private val allChannels = ArrayList<CableChannel>()
    private val channelsByGroup = HashMap<String, ArrayList<CableChannel>>()
    private val channelIndexByNumber = HashMap<Int, Int>()
    private var displayedChannels = ArrayList<CableChannel>()
    private val groupNames = ArrayList<String>()
    private val streamCache = HashMap<String, Pair<Long, ArrayList<StreamCandidate>>>()

    private var selectedGroupIndex = 0
    private var currentChannelIndex = 0
    private var tuneToken = 0
    private var digitBuffer = ""
    private var pendingZapRunnable: Runnable? = null
    private val hideBannerRunnable = Runnable {{
        infoBanner.visibility = View.GONE
    }}

    private val commitDigitsRunnable = Runnable {{
        val targetNum = digitBuffer.toIntOrNull()
        digitBuffer = ""
        numPadView.visibility = View.GONE
        if (targetNum != null) {{
            val idx = channelIndexByNumber[targetNum]
            if (idx != null) {{
                zapToChannel(idx, immediate = true)
            }} else {{
                val activeCh = allChannels.getOrNull(currentChannelIndex)
                if (activeCh != null) showInfoBanner(activeCh, "CH $targetNum not found")
            }}
        }}
    }}

    override fun onCreate(savedInstanceState: Bundle?) {{
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        ensureServerRunning()

        val root = FrameLayout(this).apply {{
            setBackgroundColor(Color.BLACK)
            isFocusable = true
            isFocusableInTouchMode = true
        }}

        playerView = PlayerView(this).apply {{
            useController = false
            setBackgroundColor(Color.BLACK)
        }}
        root.addView(
            playerView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )

        drawerOverlay = LinearLayout(this).apply {{
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(Color.parseColor("#FF101014"))
            setLayerType(View.LAYER_TYPE_HARDWARE, null)
            visibility = View.GONE
            setPadding(24, 24, 24, 24)
        }}

        val leftCol = LinearLayout(this).apply {{
            orientation = LinearLayout.VERTICAL
            setPadding(0, 0, 16, 0)
        }}

        val syncHeaderBtn = Button(this).apply {{
            text = "Sync / Plugins"
            setOnClickListener {{
                closeDrawer()
                showBridgeSyncDialog()
            }}
        }}
        leftCol.addView(
            syncHeaderBtn,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            )
        )

        groupListView = ListView(this).apply {{
            setPadding(8, 16, 8, 16)
            dividerHeight = 1
            isScrollingCacheEnabled = false
            isAnimationCacheEnabled = false
            setOnItemClickListener {{ _, _, position, _ ->
                selectedGroupIndex = position
                updateChannelColumn(groupNames[position])
            }}
        }}
        leftCol.addView(
            groupListView,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT
            )
        )

        val density = resources.displayMetrics.density
        val rowHeight = (52 * density).toInt()
        val padH = (16 * density).toInt()

        channelAdapter = object : BaseAdapter() {{
            override fun getCount(): Int = displayedChannels.size
            override fun getItem(position: Int): Any = displayedChannels[position]
            override fun getItemId(position: Int): Long = displayedChannels[position].number.toLong()
            override fun hasStableIds(): Boolean = true
            override fun getView(position: Int, convertView: View?, parent: ViewGroup?): View {{
                val tv = (convertView as? TextView) ?: TextView(this@CablePlayerActivity).apply {{
                    layoutParams = AbsListView.LayoutParams(
                        AbsListView.LayoutParams.MATCH_PARENT,
                        rowHeight
                    )
                    gravity = Gravity.CENTER_VERTICAL
                    setPadding(padH, 0, padH, 0)
                    textSize = 17f
                    setTextColor(Color.WHITE)
                    maxLines = 1
                    isSingleLine = true
                    ellipsize = TextUtils.TruncateAt.END
                }}
                tv.text = displayedChannels[position].label
                return tv
            }}
        }}

        channelListView = ListView(this).apply {{
            setPadding(16, 16, 24, 16)
            dividerHeight = 1
            isScrollingCacheEnabled = false
            isAnimationCacheEnabled = false
            adapter = channelAdapter
            setOnItemClickListener {{ _, _, position, _ ->
                val chosen = displayedChannels.getOrNull(position) ?: return@setOnItemClickListener
                closeDrawer()
                zapToChannel(chosen.globalIndex, immediate = true)
            }}
        }}

        drawerOverlay.addView(
            leftCol,
            LinearLayout.LayoutParams(340, LinearLayout.LayoutParams.MATCH_PARENT)
        )
        drawerOverlay.addView(
            channelListView,
            LinearLayout.LayoutParams(520, LinearLayout.LayoutParams.MATCH_PARENT)
        )

        root.addView(
            drawerOverlay,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
                Gravity.START
            )
        )

        infoBanner = TextView(this).apply {{
            setBackgroundColor(Color.parseColor("#CC10141C"))
            setTextColor(Color.WHITE)
            textSize = 20f
            typeface = Typeface.DEFAULT_BOLD
            setPadding(48, 28, 48, 28)
            visibility = View.GONE
        }}
        val bannerParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.BOTTOM
        ).apply {{ setMargins(60, 0, 60, 48) }}
        root.addView(infoBanner, bannerParams)
        numPadView = TextView(this).apply {{
            setBackgroundColor(Color.parseColor("#DD1E88E5"))
            setTextColor(Color.WHITE)
            textSize = 28f
            typeface = Typeface.DEFAULT_BOLD
            setPadding(36, 18, 36, 18)
            visibility = View.GONE
        }}
        val numParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.END
        ).apply {{ setMargins(0, 48, 60, 0) }}
        root.addView(numPadView, numParams)

        centerAlertView = TextView(this).apply {{
            setBackgroundColor(Color.parseColor("#CC141414"))
            setTextColor(Color.WHITE)
            textSize = 18f
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            setPadding(48, 28, 48, 28)
            visibility = View.GONE
        }}
        val centerParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.CENTER
        )
        root.addView(centerAlertView, centerParams)

        playerView.setOnClickListener {{
            if (drawerOverlay.visibility == View.VISIBLE) closeDrawer() else openDrawer()
        }}

        setContentView(root)
        loadCachedChannels()
        if (allChannels.isEmpty()) {{
            showBridgeSyncDialog()
        }} else {{
            rebuildChannelIndexes()
            refreshDrawerAdapters()
            val savedIdx = getSharedPreferences("cable_player_prefs", MODE_PRIVATE)
                .getInt("last_channel_idx", 0)
                .coerceIn(0, allChannels.lastIndex)
            zapToChannel(savedIdx, immediate = true)
        }}
    }}

    private fun ensureServerRunning() {{
        try {{
            com.cncverse.stremiobridge.repo.RepoManager.loadSavedRepos()
            if (com.cncverse.stremiobridge.plugin.GlobalPluginManager.loader == null) {{
                com.cncverse.stremiobridge.plugin.GlobalPluginManager.loader =
                    com.cncverse.stremiobridge.plugin.PluginLoader(applicationContext)
            }}
            CoroutineScope(Dispatchers.IO).launch {{
                try {{
                    val status = com.cncverse.stremiobridge.state.ServerState.status.value
                    if (status is com.cncverse.stremiobridge.state.ServerStatus.Stopped ||
                        status is com.cncverse.stremiobridge.state.ServerStatus.Error) {{
                        com.cncverse.stremiobridge.server.BridgeRuntime.startBridge(8080)
                    }}
                }} catch (_: Throwable) {{}}
            }}
        }} catch (_: Throwable) {{}}
    }}

    private fun openBridgeManager() {{
        try {{
            startActivity(Intent(this, MainActivity::class.java))
        }} catch (_: Throwable) {{}}
    }}

    private fun releasePlayerSafely() {{
        try {{
            playerView.player = null
            player?.stop()
            player?.clearMediaItems()
            player?.release()
        }} catch (_: Throwable) {{}}
        player = null
        activeHeadersSignature = ""
        activeDrmSignature = ""
    }}

    private fun rebuildChannelIndexes() {{
        channelsByGroup.clear()
        channelIndexByNumber.clear()
        for (i in allChannels.indices) {{
            val ch = allChannels[i]
            channelIndexByNumber[ch.number] = i
            var grpList = channelsByGroup[ch.group]
            if (grpList == null) {{
                grpList = ArrayList<CableChannel>()
                channelsByGroup[ch.group] = grpList
            }}
            grpList.add(ch)
        }}
    }}

    private fun refreshDrawerAdapters() {{
        groupNames.clear()
        groupNames.add("All Channels (${{allChannels.size}})")
        groupNames.addAll(channelsByGroup.keys)
        groupListView.adapter = ArrayAdapter(this, android.R.layout.simple_list_item_activated_1, groupNames)
        selectedGroupIndex = 0
        updateChannelColumn(groupNames.first())
    }}

    private fun updateChannelColumn(groupLabel: String) {{
        displayedChannels = if (selectedGroupIndex == 0) {{
            allChannels
        }} else {{
            channelsByGroup[groupLabel] ?: ArrayList<CableChannel>()
        }}
        channelAdapter?.notifyDataSetChanged()
        channelListView.setSelection(0)
    }}

    private fun openDrawer() {{
        if (allChannels.isEmpty()) {{ showBridgeSyncDialog(); return }}
        infoBanner.visibility = View.GONE
        drawerOverlay.visibility = View.VISIBLE
        val activeCh = allChannels.getOrNull(currentChannelIndex)
        val pos = if (activeCh != null) displayedChannels.indexOfFirst {{ it.number == activeCh.number }}.coerceAtLeast(0) else 0
        channelListView.setSelection(pos)
        channelListView.requestFocus()
    }}

    private fun closeDrawer() {{ drawerOverlay.visibility = View.GONE }}

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {{
        if (event.action == KeyEvent.ACTION_DOWN) {{
            val code = event.keyCode
            if (code == KeyEvent.KEYCODE_BACK) {{
                if (drawerOverlay.visibility == View.VISIBLE) {{
                    closeDrawer()
                }} else {{
                    val now = System.currentTimeMillis()
                    if (now - lastBackPressMs < 2000L) {{
                        finish()
                    }} else {{
                        lastBackPressMs = now
                        Toast.makeText(this, "Press Back again to exit", Toast.LENGTH_SHORT).show()
                    }}
                }}
                return true
            }}
            if (drawerOverlay.visibility == View.VISIBLE) {{
                return super.dispatchKeyEvent(event)
            }}
            when (code) {{
                KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_GUIDE -> {{ openDrawer(); return true }}
                KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_SETTINGS -> {{ showBridgeSyncDialog(); return true }}
                KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_CHANNEL_UP -> {{
                    if (allChannels.isNotEmpty()) zapToChannel((currentChannelIndex + 1) % allChannels.size, immediate = false)
                    return true
                }}
                KeyEvent.KEYCODE_DPAD_DOWN, KeyEvent.KEYCODE_CHANNEL_DOWN -> {{
                    if (allChannels.isNotEmpty()) {{
                        val prev = if (currentChannelIndex - 1 < 0) allChannels.lastIndex else currentChannelIndex - 1
                        zapToChannel(prev, immediate = false)
                    }}
                    return true
                }}
                in KeyEvent.KEYCODE_0..KeyEvent.KEYCODE_9 -> {{ handleDigitInput(code - KeyEvent.KEYCODE_0); return true }}
            }}
        }}
        return super.dispatchKeyEvent(event)
    }}
    private fun handleDigitInput(digit: Int) {{
        if (digitBuffer.length < 5) digitBuffer += digit.toString()
        numPadView.text = "CH $digitBuffer"
        numPadView.visibility = View.VISIBLE
        mainHandler.removeCallbacks(commitDigitsRunnable)
        mainHandler.postDelayed(commitDigitsRunnable, 1600)
    }}

    private fun showInfoBanner(ch: CableChannel, status: String = "") {{
        val suffix = if (status.isNotEmpty()) "  -  $status" else ""
        infoBanner.text = "${{ch.number}}   ${{ch.name}}\\n[${{ch.group}}]$suffix"
        infoBanner.visibility = View.VISIBLE
        mainHandler.removeCallbacks(hideBannerRunnable)
        mainHandler.postDelayed(hideBannerRunnable, 4000)
    }}

    private fun zapToChannel(index: Int, immediate: Boolean) {{
        val ch = allChannels.getOrNull(index) ?: return
        currentChannelIndex = index
        pendingZapRunnable?.let {{ mainHandler.removeCallbacks(it) }}
        centerAlertView.visibility = View.GONE
        showInfoBanner(ch, "Tuning...")

        val task = Runnable {{
            playChannelByGlobalIndex(index, 0)
        }}
        pendingZapRunnable = task
        if (immediate) {{
            task.run()
        }} else {{
            mainHandler.postDelayed(task, 350)
        }}
    }}

    private fun fetchStreamCandidates(ch: CableChannel): ArrayList<StreamCandidate> {{
        val now = System.currentTimeMillis()
        val cached = streamCache[ch.streamApi]
        if (cached != null && (now - cached.first) < 180_000L && cached.second.isNotEmpty()) {{
            return cached.second
        }}
        val req = Request.Builder().url(ch.streamApi).build()
        val json = okHttp.newCall(req).execute().use {{ JSONObject(it.body?.string() ?: "{{}}") }}
        val streams = json.optJSONArray("streams")
        val candidates = ArrayList<StreamCandidate>()
        if (streams != null) {{
            for (i in 0 until streams.length()) {{
                val s = streams.getJSONObject(i)
                val url = s.optString("url").trim()
                if (!url.startsWith("http")) continue
                val headersMap = HashMap<String, String>()
                val reqHeaders = s.optJSONObject("behaviorHints")?.optJSONObject("proxyHeaders")?.optJSONObject("request")
                    ?: s.optJSONObject("headers")
                reqHeaders?.keys()?.forEach {{ k -> headersMap[k] = reqHeaders.getString(k) }}
                val drmUrl = s.optString("drmLicenseUrl")
                    .ifEmpty {{ s.optJSONObject("drm")?.optString("licenseUrl") ?: "" }}
                    .ifEmpty {{ s.optJSONObject("behaviorHints")?.optString("drmLicenseUrl") ?: "" }}
                candidates.add(StreamCandidate(url, headersMap, drmUrl))
            }}
        }}
        if (candidates.isNotEmpty()) {{
            streamCache[ch.streamApi] = Pair(now, candidates)
        }}
        return candidates
    }}

    private fun prefetchNeighbors(index: Int) {{
        if (allChannels.size < 2) return
        val nextIdx = (index + 1) % allChannels.size
        val prevIdx = if (index - 1 < 0) allChannels.lastIndex else index - 1
        Thread {{
            try {{ fetchStreamCandidates(allChannels[nextIdx]) }} catch (_: Throwable) {{}}
            try {{ fetchStreamCandidates(allChannels[prevIdx]) }} catch (_: Throwable) {{}}
        }}.start()
    }}

    private fun playChannelByGlobalIndex(index: Int, attempt: Int = 0) {{
        val ch = allChannels.getOrNull(index) ?: return
        currentChannelIndex = index
        getSharedPreferences("cable_player_prefs", MODE_PRIVATE).edit().putInt("last_channel_idx", index).apply()

        val myToken = ++tuneToken
        player?.stop()
        player?.clearMediaItems()
        centerAlertView.visibility = View.GONE
        if (attempt > 0) showInfoBanner(ch, "Starting server ($attempt/10)...")

        Thread {{
            try {{
                val candidates = fetchStreamCandidates(ch)
                if (myToken != tuneToken) return@Thread

                mainHandler.post {{
                    if (myToken != tuneToken || isFinishing || isDestroyed) return@post
                    if (candidates.isEmpty()) {{
                        showInfoBanner(ch, "No active stream")
                        centerAlertView.text = "Stream Unavailable"
                        centerAlertView.visibility = View.VISIBLE
                    }} else {{
                        startExoCandidate(ch, candidates, 0, myToken)
                        prefetchNeighbors(index)
                    }}
                }}
            }} catch (_: Throwable) {{
                mainHandler.post {{
                    if (myToken == tuneToken && !isFinishing && !isDestroyed) {{
                        if (attempt < 10) {{
                            mainHandler.postDelayed({{
                                if (myToken == tuneToken) playChannelByGlobalIndex(index, attempt + 1)
                            }}, 2000)
                        }} else {{
                            showInfoBanner(ch, "Start server in Repos & Plugins")
                            centerAlertView.text = "Stream Unavailable\\nStart Internal Server"
                            centerAlertView.visibility = View.VISIBLE
                        }}
                    }}
                }}
            }}
        }}.start()
    }}
    private fun startExoCandidate(ch: CableChannel, candidates: ArrayList<StreamCandidate>, candIdx: Int, token: Int) {{
        if (token != tuneToken || isFinishing || isDestroyed) return
        val cand = candidates.getOrNull(candIdx) ?: run {{
            showInfoBanner(ch, "Stream unavailable")
            centerAlertView.text = "Stream Unavailable"
            centerAlertView.visibility = View.VISIBLE
            return
        }}

        val reqHeaders = LinkedHashMap<String, String>(cand.headers)
        if (!reqHeaders.containsKey("User-Agent")) {{
            reqHeaders["User-Agent"] = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"
        }}

        val headersSig = reqHeaders.toString()
        val drmSig = cand.drmLicenseUrl

        if (player == null || activeHeadersSignature != headersSig || activeDrmSignature != drmSig) {{
            releasePlayerSafely()
            activeHeadersSignature = headersSig
            activeDrmSignature = drmSig

            val bandwidthMeter = DefaultBandwidthMeter.Builder(this).build()

            val trackSelector = DefaultTrackSelector(
                this,
                AdaptiveTrackSelection.Factory(
                    10000,
                    25000,
                    25000,
                    0.75f
                )
            ).apply {{
                setParameters(
                    buildUponParameters()
                        .setMaxVideoSize(1920, 1080)
                        .setAllowVideoMixedMimeTypeAdaptiveness(false)
                        .setAllowVideoNonSeamlessAdaptiveness(false)
                        .setAllowAudioMixedMimeTypeAdaptiveness(false)
                        .setForceHighestSupportedBitrate(false)
                )
            }}

            val loadControl = DefaultLoadControl.Builder()
                .setBufferDurationsMs(
                    5000,
                    15000,
                    750,
                    1500
                )
                .setTargetBufferBytes(12 * 1024 * 1024)
                .setPrioritizeTimeOverSizeThresholds(true)
                .build()

            val renderersFactory = DefaultRenderersFactory(this)
                .setEnableDecoderFallback(true)
                .forceEnableMediaCodecAsynchronousQueueing()
                .setAllowedVideoJoiningTimeMs(5000)

            player = ExoPlayer.Builder(this, renderersFactory)
                .setBandwidthMeter(bandwidthMeter)
                .setTrackSelector(trackSelector)
                .setLoadControl(loadControl)
                .build().apply {{
                    playerView.player = this
                    setVideoScalingMode(C.VIDEO_SCALING_MODE_SCALE_TO_FIT)
                }}
        }}

        val dsFactory = OkHttpDataSource.Factory(okHttp)
            .setDefaultRequestProperties(reqHeaders)

        val mediaItemBuilder = MediaItem.Builder().setUri(cand.url)
        if (cand.drmLicenseUrl.startsWith("http")) {{
            mediaItemBuilder.setDrmConfiguration(
                MediaItem.DrmConfiguration.Builder(C.WIDEVINE_UUID)
                    .setLicenseUri(cand.drmLicenseUrl)
                    .setLicenseRequestHeaders(reqHeaders)
                    .build()
            )
        }}

        val mediaItem = mediaItemBuilder.build()
        val isHls = cand.url.contains(".m3u8", ignoreCase = true)
        val mediaSource = if (isHls) {{
            HlsMediaSource.Factory(dsFactory)
                .setAllowChunklessPreparation(true)
                .createMediaSource(mediaItem)
        }} else {{
            DefaultMediaSourceFactory(dsFactory).createMediaSource(mediaItem)
        }}

        var transientRetries = 0
        val activePlayer = player ?: return

        activePlayer.addListener(object : Player.Listener {{
            override fun onPlaybackStateChanged(state: Int) {{
                if (token != tuneToken || isFinishing || isDestroyed) return
                if (state == Player.STATE_READY) {{
                    transientRetries = 0
                    centerAlertView.visibility = View.GONE
                    val height = activePlayer.videoFormat?.height ?: 0
                    val resLabel = if (height > 0) "LIVE • ${{height}}p" else "LIVE"
                    showInfoBanner(ch, resLabel)
                }}
            }}

            override fun onPlayerError(error: PlaybackException) {{
                if (token != tuneToken || isFinishing || isDestroyed) return
                activePlayer.removeListener(this)
                val isNetworkDrop =
                    error.errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED ||
                    error.errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ||
                    error.errorCode == PlaybackException.ERROR_CODE_IO_UNSPECIFIED
                mainHandler.post {{
                    if (token != tuneToken || isFinishing || isDestroyed) return@post
                    if (isNetworkDrop && transientRetries < 2) {{
                        transientRetries++
                        showInfoBanner(ch, "Rebuffering ($transientRetries/2)...")
                        activePlayer.prepare()
                        activePlayer.playWhenReady = true
                    }} else {{
                        startExoCandidate(ch, candidates, candIdx + 1, token)
                    }}
                }}
            }}
        }})

        activePlayer.setMediaSource(mediaSource)
        activePlayer.prepare()
        activePlayer.playWhenReady = true
    }}
    private fun showBridgeSyncDialog() {{
        if (isFinishing || isDestroyed) return
        activeDialog?.dismiss()

        val repoBtn = Button(this).apply {{ text = "Open Repos & Start Internal Server" }}
        val fetchBtn = Button(this).apply {{ text = "1. Load Installed Plugins" }}
        val statusView = TextView(this).apply {{
            text = "Tap Load Installed Plugins (or Open Repos if none installed yet)."
            setPadding(0, 10, 0, 10)
        }}
        val checkContainer = LinearLayout(this).apply {{ orientation = LinearLayout.VERTICAL }}
        val saveBtn = Button(this).apply {{
            text = "2. Save & Watch Live TV"
            isEnabled = false
        }}

        val box = LinearLayout(this).apply {{
            orientation = LinearLayout.VERTICAL
            setPadding(48, 36, 48, 36)
            addView(repoBtn)
            addView(fetchBtn)
            addView(statusView)
            addView(checkContainer)
            addView(saveBtn)
        }}

        val dialog = AlertDialog.Builder(this)
            .setTitle("CNCVerse Cable TV Setup")
            .setView(ScrollView(this).apply {{ addView(box) }})
            .create()
        activeDialog = dialog

        repoBtn.setOnClickListener {{
            dialog.dismiss()
            openBridgeManager()
        }}

        val foundCats = ArrayList<CatMeta>()
        val foundBoxes = ArrayList<CheckBox>()

        fetchBtn.setOnClickListener {{
            fetchBtn.isEnabled = false
            statusView.text = "Reading internal plugins..."
            checkContainer.removeAllViews()
            foundCats.clear()
            foundBoxes.clear()

            Thread {{
                try {{
                    ensureServerRunning()
                    var manifest: JSONObject? = null
                    for (tryIdx in 1..10) {{
                        try {{
                            val req = Request.Builder().url("$bridgeBase/manifest.json").build()
                            manifest = okHttp.newCall(req).execute().use {{ JSONObject(it.body?.string() ?: "{{}}") }}
                            if ((manifest?.optJSONArray("catalogs")?.length() ?: 0) > 0) break
                        }} catch (_: Throwable) {{}}
                        runOnUiThread {{
                            if (!isFinishing && !isDestroyed) {{
                                statusView.text = "Booting server & plugins ($tryIdx/10)..."
                            }}
                        }}
                        Thread.sleep(2000)
                    }}
                    val finalManifest = manifest ?: throw IllegalStateException("Server not ready")
                    val arr = finalManifest.optJSONArray("catalogs") ?: JSONArray()
                    val parsed = ArrayList<CatMeta>()
                    for (i in 0 until arr.length()) {{
                        val c = arr.getJSONObject(i)
                        val id = c.optString("id")
                        val name = c.optString("name", id)
                        val type = c.optString("type", "tv")
                        val genres = ArrayList<String>()
                        val extras = c.optJSONArray("extra")
                        if (extras != null) {{
                            for (e in 0 until extras.length()) {{
                                val ex = extras.getJSONObject(e)
                                if (ex.optString("name") == "genre") {{
                                    val opts = ex.optJSONArray("options") ?: continue
                                    for (g in 0 until opts.length()) genres.add(opts.getString(g))
                                }}
                            }}
                        }}
                        if (id.isNotEmpty()) parsed.add(CatMeta(id, name, type, genres))
                    }}

                    runOnUiThread {{
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        fetchBtn.isEnabled = true
                        if (parsed.isEmpty()) {{
                            statusView.text = "0 plugins enabled! Tap Open Repos above to install plugins."
                            return@runOnUiThread
                        }}
                        statusView.text = "Select plugins for your Cable TV list"
                        val liveWords = listOf("tv", "live", "iptv", "sport", "cric", "tamil", "sun", "clown", "playz", "news")
                        for (cat in parsed) {{
                            val preCheck = liveWords.any {{
                                cat.name.contains(it, true) || cat.id.contains(it, true) || cat.type.equals("tv", true)
                            }}
                            val cb = CheckBox(this).apply {{
                                text = "${{cat.name}} (${{cat.genres.size + 1}} groups)"
                                isChecked = preCheck
                            }}
                            checkContainer.addView(cb)
                            foundCats.add(cat)
                            foundBoxes.add(cb)
                        }}
                        if (foundBoxes.none {{ it.isChecked }}) foundBoxes.forEach {{ it.isChecked = true }}
                        saveBtn.isEnabled = true
                        saveBtn.requestFocus()
                    }}
                }} catch (_: Throwable) {{
                    runOnUiThread {{
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        fetchBtn.isEnabled = true
                        statusView.text = "Could not connect to internal server. Tap Open Repos above."
                    }}
                }}
            }}.start()
        }}
        saveBtn.setOnClickListener {{
            val chosen = ArrayList<CatMeta>()
            for (idx in foundCats.indices) {{
                if (foundBoxes[idx].isChecked) chosen.add(foundCats[idx])
            }}
            if (chosen.isEmpty()) return@setOnClickListener
            saveBtn.isEnabled = false
            fetchBtn.isEnabled = false

            Thread {{
                try {{
                    val synced = ArrayList<CableChannel>()
                    val seenIds = HashSet<String>()
                    var num = 101

                    for (cat in chosen) {{
                        val groupTitles = ArrayList<String>()
                        val groupUrls = ArrayList<String>()
                        groupTitles.add(cat.name)
                        groupUrls.add("$bridgeBase/catalog/${{cat.type}}/${{cat.id}}.json")

                        for (g in cat.genres) {{
                            val enc = URLEncoder.encode(g, "UTF-8").replace("+", "%20")
                            groupTitles.add("${{cat.name}} - $g")
                            groupUrls.add("$bridgeBase/catalog/${{cat.type}}/${{cat.id}}/genre=$enc.json")
                        }}

                        for (uIdx in groupUrls.indices) {{
                            val groupTitle = groupTitles[uIdx]
                            val url = groupUrls[uIdx]
                            runOnUiThread {{
                                if (!isFinishing && !isDestroyed) statusView.text = "Loading $groupTitle (${{synced.size}} ch)..."
                            }}
                            val metas = try {{
                                val r = Request.Builder().url(url).build()
                                okHttp.newCall(r).execute().use {{ JSONObject(it.body?.string() ?: "{{}}").optJSONArray("metas") }}
                            }} catch (_: Throwable) {{ null }} ?: continue

                            for (m in 0 until metas.length()) {{
                                val item = metas.getJSONObject(m)
                                val itemId = item.optString("id")
                                if (itemId.isEmpty() || !seenIds.add(itemId)) continue
                                val itemType = item.optString("type", cat.type)
                                val chName = item.optString("name", "Channel $num")
                                val encId = URLEncoder.encode(itemId, "UTF-8").replace("+", "%20")
                                val gIdx = synced.size
                                synced.add(CableChannel(num++, chName, groupTitle, "$bridgeBase/stream/$itemType/$encId.json", gIdx))
                            }}
                        }}
                    }}

                    saveChannelsToCache(synced)
                    runOnUiThread {{
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        allChannels.clear()
                        allChannels.addAll(synced)
                        streamCache.clear()
                        rebuildChannelIndexes()
                        refreshDrawerAdapters()
                        dialog.dismiss()
                        if (allChannels.isNotEmpty()) {{
                            zapToChannel(0, immediate = true)
                            openDrawer()
                        }}
                    }}
                }} catch (_: Throwable) {{
                    runOnUiThread {{
                        if (!isFinishing && !isDestroyed) {{
                            saveBtn.isEnabled = true
                            fetchBtn.isEnabled = true
                            statusView.text = "Sync failed. Please try again."
                        }}
                    }}
                }}
            }}.start()
        }}

        dialog.show()
    }}

    private fun cacheFile(): File = File(filesDir, "merged_cable_channels.json")

    private fun saveChannelsToCache(list: ArrayList<CableChannel>) {{
        val arr = JSONArray()
        for (ch in list) {{
            arr.put(JSONObject().apply {{
                put("n", ch.number); put("t", ch.name); put("g", ch.group); put("u", ch.streamApi)
            }})
        }}
        cacheFile().writeText(arr.toString(), Charsets.UTF_8)
    }}

    private fun loadCachedChannels() {{
        allChannels.clear()
        val f = cacheFile()
        if (!f.exists()) return
        try {{
            val arr = JSONArray(f.readText(Charsets.UTF_8))
            for (i in 0 until arr.length()) {{
                val o = arr.getJSONObject(i)
                allChannels.add(CableChannel(o.getInt("n"), o.getString("t"), o.getString("g"), o.getString("u"), i))
            }}
        }} catch (_: Throwable) {{}}
    }}

    override fun onStop() {{
        super.onStop()
        tuneToken++
        pendingZapRunnable?.let {{ mainHandler.removeCallbacks(it) }}
        releasePlayerSafely()
    }}

    override fun onDestroy() {{
        activeDialog?.dismiss()
        activeDialog = null
        mainHandler.removeCallbacksAndMessages(null)
        releasePlayerSafely()
        super.onDestroy()
    }}
}}
"""

(pkg_dir / "CablePlayerActivity.kt").write_text(cable_code, encoding="utf-8")

if "CablePlayerActivity" not in manifest_txt:
    activity_tag = """
        <activity
            android:name=".CablePlayerActivity"
            android:label="CNCVerse Cable TV"
            android:exported="true"
            android:configChanges="orientation|screenSize|keyboard|keyboardHidden|navigation"
            android:theme="@android:style/Theme.NoTitleBar.Fullscreen">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
                <category android:name="android.intent.category.LEANBACK_LAUNCHER" />
            </intent-filter>
        </activity>
"""
    manifest_txt = manifest_txt.replace("</application>", activity_tag + "    </application>")
    manifest_path.write_text(manifest_txt, encoding="utf-8")

main_act_path = pkg_dir / "MainActivity.kt"
if main_act_path.exists():
    m_txt = main_act_path.read_text(encoding="utf-8")
    if "onStartPressed()" in m_txt and "AUTO_START_ADDED" not in m_txt:
        m_txt = m_txt.replace(
            "RepoManager.loadSavedRepos()",
            "RepoManager.loadSavedRepos()\n        onStartPressed() // AUTO_START_ADDED"
        )
        main_act_path.write_text(m_txt, encoding="utf-8")

print("Successfully injected CablePlayerActivity into", pkg)
