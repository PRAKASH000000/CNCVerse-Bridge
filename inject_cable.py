import base64
import pathlib
import re

# 1. Auto-detect CNCVerse-Bridge's exact Android package & source directory
manifest_path = pathlib.Path("app/src/main/AndroidManifest.xml")
manifest_txt = manifest_path.read_text(encoding="utf-8")

gradle_app = pathlib.Path("app/build.gradle.kts")
if not gradle_app.exists():
    gradle_app = pathlib.Path("app/build.gradle")
gradle_txt = gradle_app.read_text(encoding="utf-8")

ns_match = re.search(r'namespace\s*=?\s*["\']([^"\']+)["\']', gradle_txt)
pkg_match = re.search(r'package\s*=\s*["\']([^"\']+)["\']', manifest_txt)
pkg = ns_match.group(1) if ns_match else (pkg_match.group(1) if pkg_match else "com.nivincnc.bridge")

pkg_dir = pathlib.Path("app/src/main/java") / pkg.replace(".", "/")
if not pkg_dir.exists():
    pkg_dir = pathlib.Path("app/src/main/kotlin") / pkg.replace(".", "/")
pkg_dir.mkdir(parents=True, exist_ok=True)

# 2. Ensure Media3 ExoPlayer + UI + OkHttp dependencies exist
deps_to_add = [
    'implementation("androidx.media3:media3-exoplayer:1.4.1")',
    'implementation("androidx.media3:media3-ui:1.4.1")',
    'implementation("androidx.media3:media3-exoplayer-hls:1.4.1")',
    'implementation("androidx.media3:media3-exoplayer-dash:1.4.1")',
    'implementation("androidx.media3:media3-datasource-okhttp:1.4.1")',
    'implementation("com.squareup.okhttp3:okhttp:4.12.0")',
]
if gradle_app.name.endswith(".kts"):
    add_block = "\n    " + "\n    ".join(d for d in deps_to_add if d.split(":")[1] not in gradle_txt)
else:
    add_block = "\n    " + "\n    ".join(
        d.replace('("', " '").replace('")', "'") for d in deps_to_add if d.split(":")[1] not in gradle_txt
    )

if add_block.strip():
    gradle_txt = re.sub(r"dependencies\s*\{", "dependencies {" + add_block, gradle_txt, count=1)
    gradle_app.write_text(gradle_txt, encoding="utf-8")

# 3. Write CablePlayerActivity.kt cleanly
cable_code = f"""package {pkg}

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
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
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.PlayerView
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class CablePlayerActivity : Activity() {{

    data class CableChannel(
        val number: Int,
        val name: String,
        val group: String,
        val streamApi: String
    )

    data class StreamCandidate(val url: String, val headers: Map<String, String>)

    private val bridgeBase = "http:" + "//127.0.0.1:8080"

    private val okHttp = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    private val mainHandler = Handler(Looper.getMainLooper())
    private var player: ExoPlayer? = null
    private lateinit var playerView: PlayerView

    private lateinit var drawerOverlay: LinearLayout
    private lateinit var groupListView: ListView
    private lateinit var channelListView: ListView
    private lateinit var infoBanner: TextView
    private lateinit var numPadView: TextView

    private val allChannels = mutableListOf<CableChannel>()
    private val groupNames = mutableListOf<String>()
    private var filteredChannels = listOf<CableChannel>()
    private var currentChannelIndex = 0
    private var selectedGroupIndex = 0

    @Volatile
    private var tuneToken = 0

    private var digitBuffer = ""
    private val hideBannerRunnable = Runnable {{ infoBanner.visibility = View.GONE }}
    private val commitDigitsRunnable = Runnable {{
        val targetNum = digitBuffer.toIntOrNull()
        digitBuffer = ""
        numPadView.visibility = View.GONE
        if (targetNum != null) {{
            val idx = allChannels.indexOfFirst {{ it.number == targetNum }}
            if (idx >= 0) playChannelByGlobalIndex(idx)
            else Toast.makeText(this, "Channel $targetNum not found", Toast.LENGTH_SHORT).show()
        }}
    }}

    override fun onCreate(savedInstanceState: Bundle?) {{
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val root = FrameLayout(this).apply {{ setBackgroundColor(Color.BLACK) }}

        playerView = PlayerView(this).apply {{
            useController = false
            isFocusable = false
        }}
        root.addView(playerView, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT
        ))

        drawerOverlay = LinearLayout(this).apply {{
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(Color.parseColor("#D910141C"))
            visibility = View.GONE
        }}

        val leftCol = LinearLayout(this).apply {{
            orientation = LinearLayout.VERTICAL
            setPadding(24, 32, 12, 32)
            setBackgroundColor(Color.parseColor("#E6181E29"))
        }}

        val manageReposBtn = Button(this).apply {{
            text = "Repos & Plugins"
            textSize = 13f
            setOnClickListener {{ openBridgeManager() }}
        }}
        leftCol.addView(manageReposBtn)

        val syncTopBtn = Button(this).apply {{
            text = "Sync Channel List"
            textSize = 13f
            setOnClickListener {{ showBridgeSyncDialog() }}
        }}
        leftCol.addView(syncTopBtn)

        groupListView = ListView(this).apply {{
            choiceMode = ListView.CHOICE_MODE_SINGLE
            dividerHeight = 1
        }}
        leftCol.addView(groupListView, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.MATCH_PARENT
        ))

        channelListView = ListView(this).apply {{
            setPadding(16, 32, 24, 32)
            dividerHeight = 1
        }}

        drawerOverlay.addView(leftCol, LinearLayout.LayoutParams(360, LinearLayout.LayoutParams.MATCH_PARENT))
        drawerOverlay.addView(channelListView, LinearLayout.LayoutParams(520, LinearLayout.LayoutParams.MATCH_PARENT))

        root.addView(drawerOverlay, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.MATCH_PARENT, Gravity.START
        ))

        infoBanner = TextView(this).apply {{
            setBackgroundColor(Color.parseColor("#CC10141C"))
            setTextColor(Color.WHITE)
            textSize = 20f
            typeface = Typeface.DEFAULT_BOLD
            setPadding(48, 28, 48, 28)
            visibility = View.GONE
        }}
        val bannerParams = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM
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
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.END
        ).apply {{ setMargins(0, 48, 60, 0) }}
        root.addView(numPadView, numParams)

        setContentView(root)
        wireDrawerEvents()

        loadCachedChannels()
        if (allChannels.isEmpty()) {{
            showBridgeSyncDialog()
        }} else {{
            val prefs = getSharedPreferences("cable_player_prefs", MODE_PRIVATE)
            val lastIdx = prefs.getInt("last_channel_idx", 0).coerceIn(0, allChannels.lastIndex)
            refreshDrawerAdapters()
            playChannelByGlobalIndex(lastIdx)
        }}
    }}

    private fun openBridgeManager() {{
        val launch = packageManager.getLaunchIntentForPackage(packageName)?.apply {{
            addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
        }}
        if (launch != null) startActivity(launch)
    }}

    private fun wireDrawerEvents() {{
        groupListView.setOnItemClickListener {{ _, _, position, _ ->
            selectedGroupIndex = position
            updateChannelColumn(groupNames[position])
            channelListView.requestFocus()
        }}
        groupListView.setOnItemSelectedListener(object : android.widget.AdapterView.OnItemSelectedListener {{
            override fun onItemSelected(parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long) {{
                selectedGroupIndex = position
                updateChannelColumn(groupNames[position])
            }}
            override fun onNothingSelected(parent: android.widget.AdapterView<*>?) {{}}
        }})
        channelListView.setOnItemClickListener {{ _, _, position, _ ->
            val ch = filteredChannels.getOrNull(position) ?: return@setOnItemClickListener
            val globalIdx = allChannels.indexOfFirst {{ it.number == ch.number }}
            if (globalIdx >= 0) {{
                closeDrawer()
                playChannelByGlobalIndex(globalIdx)
}}
}}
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
if (drawerOverlay.visibility == View.VISIBLE) {{
if (code == KeyEvent.KEYCODE_BACK) {{ closeDrawer(); return true }}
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
infoBanner.text = "${{ch.number}}   ${{ch.name}}\n[${{ch.group}}]$suffix"
infoBanner.visibility = View.VISIBLE
mainHandler.removeCallbacks(hideBannerRunnable)
mainHandler.postDelayed(hideBannerRunnable, 4000)
}}
private fun playChannelByGlobalIndex(index: Int) {{
val ch = allChannels.getOrNull(index) ?: return
currentChannelIndex = index
getSharedPreferences("cable_player_prefs", MODE_PRIVATE).edit().putInt("last_channel_idx", index).apply()
val myToken = ++tuneToken
player?.stop()
showInfoBanner(ch, "Tuning...")
Thread {{
try {{
val req = Request.Builder().url(ch.streamApi).build()
val json = okHttp.newCall(req).execute().use {{ JSONObject(it.body?.string() ?: "{{}}") }}
if (myToken != tuneToken) return@Thread
val streams = json.optJSONArray("streams")
val candidates = mutableListOf()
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
if (myToken != tuneToken) return@post
if (candidates.isEmpty()) showInfoBanner(ch, "No active stream")
else startExoCandidate(ch, candidates, 0, myToken)
}}
}} catch (e: Exception) {{
mainHandler.post {{
if (myToken == tuneToken) showInfoBanner(ch, "Start server in Repos & Plugins")
}}
}}
}}.start()
}}
private fun startExoCandidate(ch: CableChannel, candidates: List, candIdx: Int, token: Int) {{
if (token != tuneToken) return
val cand = candidates.getOrNull(candIdx) ?: run {{
showInfoBanner(ch, "Stream unavailable")
return
}}
player?.release()
val dsFactory = OkHttpDataSource.Factory(okHttp).setDefaultRequestProperties(cand.headers)
player = ExoPlayer.Builder(this)
.setMediaSourceFactory(DefaultMediaSourceFactory(dsFactory))
.build().apply {{
playerView.player = this
addListener(object : Player.Listener {{
override fun onPlaybackStateChanged(state: Int) {{
if (state == Player.STATE_READY && token == tuneToken) showInfoBanner(ch, "LIVE")
}}
override fun onPlayerError(error: PlaybackException) {{
if (token == tuneToken) startExoCandidate(ch, candidates, candIdx + 1, token)
}}
}})
setMediaItem(MediaItem.fromUri(cand.url))
prepare()
playWhenReady = true
}}
}}
private fun showBridgeSyncDialog() {{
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
repoBtn.setOnClickListener {{
dialog.dismiss()
openBridgeManager()
}}
data class CatMeta(val id: String, val name: String, val type: String, val genres: List)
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
val parsed = mutableListOf()
for (i in 0 until arr.length()) {{
val c = arr.getJSONObject(i)
val id = c.optString("id")
val name = c.optString("name", id)
val type = c.optString("type", "tv")
val genres = mutableListOf()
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
}} catch (e: Exception) {{
runOnUiThread {{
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
val synced = mutableListOf()
val seenIds = mutableSetOf()
var num = 101
for (cat in chosen) {{
val endpoints = mutableListOf<Pair<String, String>>()
endpoints.add(cat.name to "$bridgeBase/catalog/${{cat.type}}/${{cat.id}}.json")
for (g in cat.genres) {{
val enc = URLEncoder.encode(g, "UTF-8").replace("+", "%20")
endpoints.add("${{cat.name}} - $g" to "$bridgeBase/catalog/${{cat.type}}/${{cat.id}}/genre=$enc.json")
}}
for ((groupTitle, url) in endpoints) {{
runOnUiThread {{ statusView.text = "Loading $groupTitle (${{synced.size}} ch)..." }}
val metas = try {{
val r = Request.Builder().url(url).build()
okHttp.newCall(r).execute().use {{ JSONObject(it.body?.string() ?: "{{}}").optJSONArray("metas") }}
}} catch (_: Exception) {{ null }} ?: continue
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
allChannels.clear()
allChannels.addAll(synced)
refreshDrawerAdapters()
dialog.dismiss()
if (allChannels.isNotEmpty()) {{
playChannelByGlobalIndex(0)
openDrawer()
}}
}}
}}.start()
}}
dialog.show()
}}
private fun cacheFile(): File = File(filesDir, "merged_cable_channels.json")
private fun saveChannelsToCache(list: List) {{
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
}} catch (_: Exception) {{}}
}}
override fun onStop() {{
super.onStop()
tuneToken++
player?.release()
player = null
}}
}}
"""

# Auto-fix any  angle brackets stripped by mobile browser paste

fixes = [
("val allChannels = mutableListOf()", "val allChannels = mutableListOf()"),
("val groupNames = mutableListOf()", "val groupNames = mutableListOf()"),
("var filteredChannels = listOf()", "var filteredChannels = listOf()"),
("val candidates = mutableListOf()", "val candidates = mutableListOf()"),
("candidates: List,", "candidates: List,"),
("val genres: List)", "val genres: List)"),
("val foundCats = mutableListOf()", "val foundCats = mutableListOf<Pair<CatMeta, CheckBox>>()"),
("val parsed = mutableListOf()", "val parsed = mutableListOf()"),
("val genres = mutableListOf()", "val genres = mutableListOf()"),
("val synced = mutableListOf()", "val synced = mutableListOf()"),
("val endpoints = mutableListOf()", "val endpoints = mutableListOf<Pair<String, String>>()"),
("val seenIds = mutableSetOf()", "val seenIds = mutableSetOf()"),
("list: List)", "list: List)"),
]
for bad, good in fixes:
cable_code = cable_code.replace(bad, good)
(pkg_dir / "CablePlayerActivity.kt").write_text(cable_code, encoding="utf-8")

4. Register CablePlayerActivity in AndroidManifest.xml (using Base64 so http:// namespace stays exact)

if "CablePlayerActivity" not in manifest_txt:
activity_b64 = (
"CiAgICAgICAgPGFjdGl2aXR5CiAgICAgICAgICAgIGFuZHJvaWQ6bmFtZT0iLkNhYmxlUGxheWVy"
"QWN0aXZpdHkiCiAgICAgICAgICAgIGFuZHJvaWQ6bGFiZWw9IkNOQ1ZlcnNlIENhYmxlIFRWIgog"
"ICAgICAgICAgICBhbmRyb2lkOmV4cG9ydGVkPSJ0cnVlIgogICAgICAgICAgICBhbmRyb2lkOmNv"
"bmZpZ0NoYW5nZXM9Im9yaWVudGF0aW9ufHNjcmVlblNpemV8a2V5Ym9hcmR8a2V5Ym9hcmRIaWRk"
"ZW58bmF2aWdhdGlvbiIKICAgICAgICAgICAgYW5kcm9pZDp0aGVtZT0iQGFuZHJvaWQ6c3R5bGUv"
"VGhlbWUuTm9UaXRsZUJhci5GdWxsc2NyZWVuIj4KICAgICAgICAgICAgPGludGVudC1maWx0ZXI+"
"CiAgICAgICAgICAgICAgICA8YWN0aW9uIGFuZHJvaWQ6bmFtZT0iYW5kcm9pZC5pbnRlbnQuYWN0"
"aW9uLk1BSU4iIC8+CiAgICAgICAgICAgICAgICA8Y2F0ZWdvcnkgYW5kcm9pZDpuYW1lPSJhbmRy"
"b2lkLmludGVudC5jYXRlZ29yeS5MQVVOQ0hFUiIgLz4KICAgICAgICAgICAgICAgIDxjYXRlZ29y"
"eSBhbmRyb2lkOm5hbWU9ImFuZHJvaWQuaW50ZW50LmNhdGVnb3J5LkxFQU5CQUNLX0xBVU5DSEVS"
"IiAvPgogICAgICAgICAgICA8L2ludGVudC1maWx0ZXI+CiAgICAgICAgPC9hY3Rpdml0eT4K"
)
activity_tag = base64.b64decode(activity_b64).decode("utf-8")
manifest_txt = manifest_txt.replace("", activity_tag + "\n    ")
manifest_path.write_text(manifest_txt, encoding="utf-8")
print("Successfully injected CablePlayerActivity into", pkg)
