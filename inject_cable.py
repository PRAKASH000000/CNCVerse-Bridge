import base64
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
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.trackselection.AdaptiveTrackSelection
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.upstream.DefaultBandwidthMeter
import androidx.media3.ui.PlayerView
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

data class CableChannel(
    val number: Int,
    val name: String,
    val group: String,
    val streamApi: String
)

data class StreamCandidate(
    val url: String,
    val headers: Map<String, String>
)

class CablePlayerActivity : Activity() {{

    private val bridgeBase = "http://127.0.0.1:8080"
    private val mainHandler = Handler(Looper.getMainLooper())

    private val okHttp = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(12, TimeUnit.SECONDS)
        .build()

    private lateinit var playerView: PlayerView
    private var player: ExoPlayer? = null

    private lateinit var drawerOverlay: LinearLayout
    private lateinit var groupListView: ListView
    private lateinit var channelListView: ListView
    private lateinit var infoBanner: TextView
    private lateinit var numPadView: TextView
    private lateinit var centerAlertView: TextView

    private var activeDialog: AlertDialog? = null
    private var lastBackPressMs: Long = 0L

    private val allChannels = mutableListOf<CableChannel>()
    private var filteredChannels = listOf<CableChannel>()
    private val groupNames = mutableListOf<String>()
    private var selectedGroupIndex = 0
    private var currentChannelIndex = 0

    private var tuneToken = 0
    private var digitBuffer = ""

    private val hideBannerRunnable = Runnable {{
        infoBanner.visibility = View.GONE
    }}

    private val commitDigitsRunnable = Runnable {{
        val targetNum = digitBuffer.toIntOrNull()
        digitBuffer = ""
        numPadView.visibility = View.GONE
        if (targetNum != null) {{
            val idx = allChannels.indexOfFirst {{ it.number == targetNum }}
            if (idx >= 0) {{
                playChannelByGlobalIndex(idx)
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
            setBackgroundColor(Color.parseColor("#E6101014"))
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

        channelListView = ListView(this).apply {{
            setPadding(16, 32, 24, 32)
            dividerHeight = 1
            setOnItemClickListener {{ _, _, position, _ ->
                val chosen = filteredChannels.getOrNull(position) ?: return@setOnItemClickListener
                val globalIdx = allChannels.indexOfFirst {{ it.number == chosen.number }}
                closeDrawer()
                if (globalIdx >= 0) playChannelByGlobalIndex(globalIdx)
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
refreshDrawerAdapters()
val savedIdx = getSharedPreferences("cable_player_prefs", MODE_PRIVATE)
.getInt("last_channel_idx", 0)
.coerceIn(0, allChannels.lastIndex)
playChannelByGlobalIndex(savedIdx)
}}
}}
private fun ensureServerRunning() {{
    try {{
        if (com.cncverse.stremiobridge.plugin.GlobalPluginManager.loader == null) {{
            com.cncverse.stremiobridge.plugin.GlobalPluginManager.loader =
                com.cncverse.stremiobridge.plugin.PluginLoader(applicationContext)
        }}
        val intent = Intent(this, StremioForegroundService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {{
            startForegroundService(intent)
        }} else {{
            startService(intent)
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
}}
private fun refreshDrawerAdapters() {{
groupNames.clear()
groupNames.add("All Channels (${{allChannels.size}})")
groupNames.addAll(allChannels.map {{ it.group }}.distinct())
groupListView.adapter = ArrayAdapter(this, android.R.layout.simple_list_item_activated_1, groupNames)
selectedGroupIndex = 0
updateChannelColumn(groupNames.first())
}}
private fun updateChannelColumn(groupLabel: String) {{
filteredChannels = if (selectedGroupIndex == 0) allChannels else allChannels.filter {{ it.group == groupLabel }}
val labels = filteredChannels.map {{ "${{it.number}}   ${{it.name}}" }}
channelListView.adapter = ArrayAdapter(this, android.R.layout.simple_list_item_1, labels)
}}
private fun openDrawer() {{
if (allChannels.isEmpty()) {{ showBridgeSyncDialog(); return }}
infoBanner.visibility = View.GONE
drawerOverlay.visibility = View.VISIBLE
val activeCh = allChannels.getOrNull(currentChannelIndex)
val pos = if (activeCh != null) filteredChannels.indexOfFirst {{ it.number == activeCh.number }}.coerceAtLeast(0) else 0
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
if (allChannels.isNotEmpty()) playChannelByGlobalIndex((currentChannelIndex + 1) % allChannels.size)
return true
}}
KeyEvent.KEYCODE_DPAD_DOWN, KeyEvent.KEYCODE_CHANNEL_DOWN -> {{
if (allChannels.isNotEmpty()) {{
val prev = if (currentChannelIndex - 1 < 0) allChannels.lastIndex else currentChannelIndex - 1
playChannelByGlobalIndex(prev)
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
private fun playChannelByGlobalIndex(index: Int) {{
val ch = allChannels.getOrNull(index) ?: return
currentChannelIndex = index
getSharedPreferences("cable_player_prefs", MODE_PRIVATE).edit().putInt("last_channel_idx", index).apply()
val myToken = ++tuneToken
releasePlayerSafely()
centerAlertView.visibility = View.GONE
showInfoBanner(ch, "Tuning...")
Thread {{
try {{
val req = Request.Builder().url(ch.streamApi).build()
val json = okHttp.newCall(req).execute().use {{ JSONObject(it.body?.string() ?: "{{}}") }}
if (myToken != tuneToken) return@Thread
val streams = json.optJSONArray("streams")
val candidates = mutableListOf<StreamCandidate>()
if (streams != null) {{
for (i in 0 until streams.length()) {{
val s = streams.getJSONObject(i)
val url = s.optString("url").trim()
if (!url.startsWith("http")) continue
val headersMap = mutableMapOf<String, String>()
val reqHeaders = s.optJSONObject("behaviorHints")?.optJSONObject("proxyHeaders")?.optJSONObject("request")
?: s.optJSONObject("headers")
reqHeaders?.keys()?.forEach {{ k -> headersMap[k] = reqHeaders.getString(k) }}
candidates.add(StreamCandidate(url, headersMap))
}}
}}
mainHandler.post {{
if (myToken != tuneToken || isFinishing || isDestroyed) return@post
if (candidates.isEmpty()) {{
showInfoBanner(ch, "No active stream")
centerAlertView.text = "Stream Unavailable"
centerAlertView.visibility = View.VISIBLE
}} else {{
startExoCandidate(ch, candidates, 0, myToken)
}}
}}
}} catch (_: Throwable) {{
mainHandler.post {{
if (myToken == tuneToken && !isFinishing && !isDestroyed) {{
showInfoBanner(ch, "Start server in Repos & Plugins")
centerAlertView.text = "Stream Unavailable\\nStart Internal Server"
centerAlertView.visibility = View.VISIBLE
}}
}}
}}
}}.start()
}}
private fun startExoCandidate(ch: CableChannel, candidates: List<StreamCandidate>, candIdx: Int, token: Int) {{
    if (token != tuneToken || isFinishing || isDestroyed) return
    val cand = candidates.getOrNull(candIdx) ?: run {{
        showInfoBanner(ch, "Stream unavailable")
        centerAlertView.text = "Stream Unavailable"
        centerAlertView.visibility = View.VISIBLE
        return
    }}

    releasePlayerSafely()

    val bandwidthMeter = DefaultBandwidthMeter.Builder(this).build()

    val trackSelector = DefaultTrackSelector(
        this,
        AdaptiveTrackSelection.Factory(
            6000,
            15000,
            15000,
            0.70f
        )
    ).apply {{
        setParameters(
            buildUponParameters()
                .setMaxVideoSize(1920, 1080)
                .setAllowVideoMixedMimeTypeAdaptiveness(true)
                .setAllowAudioMixedMimeTypeAdaptiveness(true)
                .setForceHighestSupportedBitrate(false)
        )
    }}

    val loadControl = DefaultLoadControl.Builder()
        .setBufferDurationsMs(
            4000,
            10000,
            1500,
            2500
        )
        .setTargetBufferBytes(8 * 1024 * 1024)
        .setPrioritizeTimeOverSizeThresholds(true)
        .build()

    val renderersFactory = DefaultRenderersFactory(this)
        .setEnableDecoderFallback(true)
        .setAllowedVideoJoiningTimeMs(5000)

    val dsFactory = OkHttpDataSource.Factory(okHttp)
        .setDefaultRequestProperties(cand.headers)
        .setTransferListener(bandwidthMeter)

    var transientRetries = 0

    player = ExoPlayer.Builder(this, renderersFactory)
        .setBandwidthMeter(bandwidthMeter)
        .setTrackSelector(trackSelector)
        .setLoadControl(loadControl)
        .setMediaSourceFactory(DefaultMediaSourceFactory(dsFactory))
        .build().apply {{
            playerView.player = this
            setVideoScalingMode(androidx.media3.common.C.VIDEO_SCALING_MODE_SCALE_TO_FIT)
            addListener(object : Player.Listener {{
                override fun onPlaybackStateChanged(state: Int) {{
                    if (token != tuneToken || isFinishing || isDestroyed) return
                    if (state == Player.STATE_READY) {{
                        transientRetries = 0
                        centerAlertView.visibility = View.GONE
                        val height = videoFormat?.height ?: 0
                        val resLabel = if (height > 0) "LIVE • ${{height}}p" else "LIVE"
                        showInfoBanner(ch, resLabel)
                    }}
                }}

                override fun onPlayerError(error: PlaybackException) {{
                    if (token != tuneToken || isFinishing || isDestroyed) return
                    val isNetworkDrop =
                        error.errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED ||
                        error.errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ||
                        error.errorCode == PlaybackException.ERROR_CODE_IO_UNSPECIFIED ||
                        error.errorCode == PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED
                    if (isNetworkDrop && transientRetries < 2) {{
                        transientRetries++
                        showInfoBanner(ch, "Rebuffering ($transientRetries/2)...")
                        mainHandler.postDelayed({{
                            if (token == tuneToken && !isFinishing && !isDestroyed) {{
                                prepare()
                                playWhenReady = true
                            }}
                        }}, 1200)
                    }} else {{
                        startExoCandidate(ch, candidates, candIdx + 1, token)
                    }}
                }}
            }})
            setMediaItem(MediaItem.fromUri(cand.url))
            prepare()
            playWhenReady = true
        }}
}}

private fun showBridgeSyncDialog() {{
if (isFinishing || isDestroyed) return
activeDialog?.dismiss()
val repoBtn = Button(this).apply {{ text = "Open Repos & Start Internal Server" }}
val fetchBtn = Button(this).apply {{ text = "1. Load Installed Plugins" }}
val statusView = TextView(this).apply {{
text = "First add repos and start the server, then tap Load Installed Plugins."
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
data class CatMeta(val id: String, val name: String, val type: String, val genres: List<String>)
val foundCats = mutableListOf<Pair<CatMeta, CheckBox>>()
fetchBtn.setOnClickListener {{
fetchBtn.isEnabled = false
statusView.text = "Reading internal plugins..."
checkContainer.removeAllViews()
foundCats.clear()
Thread {{
try {{
val req = Request.Builder().url("$bridgeBase/manifest.json").build()
val manifest = okHttp.newCall(req).execute().use {{ JSONObject(it.body?.string() ?: "{{}}") }}
val arr = manifest.optJSONArray("catalogs") ?: JSONArray()
val parsed = mutableListOf<CatMeta>()
for (i in 0 until arr.length()) {{
val c = arr.getJSONObject(i)
val id = c.optString("id")
val name = c.optString("name", id)
val type = c.optString("type", "tv")
val genres = mutableListOf<String>()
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
statusView.text = "Server stopped or 0 plugins enabled! Tap Open Repos above first."
return@runOnUiThread
}}
statusView.text = "Select plugins for your Cable TV list"
val liveWords = listOf("tv", "live", "iptv", "sport", "cric", "tamil", "clown", "playz", "news")
for (cat in parsed) {{
val preCheck = liveWords.any {{
cat.name.contains(it, true) || cat.id.contains(it, true) || cat.type.equals("tv", true)
}}
val cb = CheckBox(this).apply {{
text = "${{cat.name}} (${{cat.genres.size + 1}} groups)"
isChecked = preCheck
}}
checkContainer.addView(cb)
foundCats.add(cat to cb)
}}
if (foundCats.none {{ it.second.isChecked }}) foundCats.forEach {{ it.second.isChecked = true }}
saveBtn.isEnabled = true
saveBtn.requestFocus()
}}
}} catch (_: Throwable) {{
runOnUiThread {{
if (isFinishing || isDestroyed) return@runOnUiThread
fetchBtn.isEnabled = true
statusView.text = "Internal server not started yet. Tap Open Repos & Start Server above."
}}
}}
}}.start()
}}
saveBtn.setOnClickListener {{
val chosen = foundCats.filter {{ it.second.isChecked }}.map {{ it.first }}
if (chosen.isEmpty()) return@setOnClickListener
saveBtn.isEnabled = false
fetchBtn.isEnabled = false
Thread {{
try {{
val synced = mutableListOf<CableChannel>()
val seenIds = mutableSetOf<String>()
var num = 101
for (cat in chosen) {{
val endpoints = mutableListOf<Pair<String, String>>()
endpoints.add(cat.name to "$bridgeBase/catalog/${{cat.type}}/${{cat.id}}.json")
for (g in cat.genres) {{
val enc = URLEncoder.encode(g, "UTF-8").replace("+", "%20")
endpoints.add("${{cat.name}} - $g" to "$bridgeBase/catalog/${{cat.type}}/${{cat.id}}/genre=$enc.json")
}}
for ((groupTitle, url) in endpoints) {{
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
synced.add(CableChannel(num++, chName, groupTitle, "$bridgeBase/stream/$itemType/$encId.json"))
}}
}}
}}
saveChannelsToCache(synced)
runOnUiThread {{
if (isFinishing || isDestroyed) return@runOnUiThread
allChannels.clear()
allChannels.addAll(synced)
refreshDrawerAdapters()
dialog.dismiss()
if (allChannels.isNotEmpty()) {{
playChannelByGlobalIndex(0)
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
private fun saveChannelsToCache(list: List<CableChannel>) {{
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
allChannels.add(CableChannel(o.getInt("n"), o.getString("t"), o.getString("g"), o.getString("u")))
}}
}} catch (_: Throwable) {{}}
}}
override fun onStop() {{
super.onStop()
tuneToken++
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

print("Successfully injected CablePlayerActivity into", pkg)
