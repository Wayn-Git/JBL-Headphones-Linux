package io.github.wayngit.jbl770nc

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import android.provider.Settings
import android.view.KeyEvent
import androidx.core.content.FileProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.time.Instant
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.PI
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * Full /api/... router matching every GET/POST/DELETE route and SSE payload expected by web/index.html.
 */
class ApiRouter(
    private val context: Context,
    private val adapter: BluetoothAdapter?,
    private val pushNamedEvent: (String, String) -> Unit,
    private val pushAudioFrame: (String) -> Unit
) {
    private val prefs = context.getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val stateLock = Any()

    private val race = JblRaceClient(
        adapter = adapter,
        onPushEvent = { ev -> handleRacePush(ev) },
        onDisconnect = { reason -> handleTransportDisconnect(reason) }
    )

    @Volatile
    private var appForeground = true

    private var selectedMac: String?
        get() = prefs.getString("address", null)
        set(value) { prefs.edit().putString("address", value).apply() }

    private val liveState = HashMap<String, Any?>()
    @Volatile private var eqWriting = false
    @Volatile private var lastAncMode: String? = null
    @Volatile private var pausedByTalkThru = false
    @Volatile private var activeHostId: String = "phone"
    @Volatile private var activeHostName: String = localPhoneName()
    @Volatile private var activeHostKind: String = "phone"
    @Volatile private var manualHandoffPc = false

    // Sleep timer state
    private val sleepLock = Any()
    private var sleepJob: Job? = null
    private var sleepDeadlineMs: Long = 0L
    private var sleepTotalSecs: Int = 0
    private var sleepPauseMedia: Boolean = true

    // Find ping state
    private val finderLock = Any()
    private val pingActive = AtomicBoolean(false)
    private var pingThread: Thread? = null
    private var finderElapsed = 0
    private var finderTotal = 20
    private var finderVolumePct = 40
    private var finderMethod = "a2dp"

    // Volume guard state
    private val vgLock = Any()
    private var vgJob: Job? = null
    private var vgExposureSecs = 0.0
    private var vgCoolSecs = 0.0
    private var vgAlerted = false
    private var vgPlaying = false
    private var vgVolPct: Int? = null
    private var vgLastEmitMs = 0L

    // Audio stream subscriber state
    private val audioStreamActive = AtomicBoolean(false)
    private var audioStreamJob: Job? = null

    // App update state
    private val updateLock = Any()
    private var updateJob: Job? = null
    private var updateState = JSONObject()
        .put("ok", true)
        .put("status", "idle")
        .put("currentVersion", BuildConfig.VERSION_NAME)
        .put("currentCommit", "")
        .put("availableVersion", JSONObject.NULL)
        .put("availableTag", JSONObject.NULL)
        .put("releaseNotes", "")
        .put("releaseUrl", "https://github.com/Wayn-Git/JBL-Headphones-Linux/releases")
        .put("downloadUrl", JSONObject.NULL)
        .put("checkedAt", JSONObject.NULL)
        .put("error", JSONObject.NULL)
        .put("progress", 0)
        .put("canSelfUpdate", false)
        .put("appliedOnDisk", false)
        .put("runtime", "android")
    @Volatile private var downloadedApkPath: String? = null

    init {
        JblNotifications.onReleaseRequested = { releaseRfcomm() }
        startVolumeGuardLoop()
        startStartupUpdateCheck()
    }

    @SuppressLint("MissingPermission")
    private fun localPhoneName(): String {
        val btAdapterName = try {
            adapter?.name?.trim()
        } catch (_: SecurityException) {
            null
        }
        if (!btAdapterName.isNullOrBlank()) return btAdapterName
        val btName = try {
            Settings.Secure.getString(context.contentResolver, "bluetooth_name")?.trim()
                ?: Settings.Global.getString(context.contentResolver, "device_name")?.trim()
        } catch (_: Exception) {
            null
        }
        if (!btName.isNullOrBlank()) return btName
        val mfg = Build.MANUFACTURER?.trim().orEmpty()
        val model = Build.MODEL?.trim().orEmpty()
        return when {
            model.isBlank() -> "Android Phone"
            mfg.isBlank() || model.startsWith(mfg, ignoreCase = true) -> model
            else -> "$mfg $model"
        }
    }

    fun onForeground() {
        appForeground = true
        scope.launch {
            try {
                val mac = selectedMac ?: race.findJblAddress(null) ?: return@launch
                if (isBluetoothBondedAndConnected(mac) && !race.isConnected(mac)) {
                    race.ensureConnected(mac)
                }
                syncKeepAwakeState()
            } catch (_: Exception) {
            }
        }
    }

    private fun syncKeepAwakeState(connectedOverride: Boolean? = null) {
        val cfg = readConfigObject()
        val keepAwake = cfg.optBoolean("keep_awake_connected", true)
        val connected = connectedOverride ?: (
            JblKeepAwakeService.isAudioHeadsetConnected(context) || race.isConnected()
        )
        prefs.edit().putBoolean("manual_handoff_pc", manualHandoffPc).apply()
        val shouldRun = keepAwake && connected && !manualHandoffPc && (appForeground || JblKeepAwakeService.isAudioHeadsetConnected(context))
        JblKeepAwakeService.sync(context, shouldRun)
    }



    fun onBackground() {
        appForeground = false
    }

    fun onPermissionsGranted() {
        emitEvent("bluez_connected", JSONObject().put("address", selectedMac ?: JSONObject.NULL))
    }

    fun onBluetoothDeviceConnected(address: String?) {
        if (!appForeground) return
        scope.launch {
            val mac = try {
                address?.uppercase() ?: selectedMac ?: race.findJblAddress(null)
            } catch (_: Exception) {
                null
            } ?: return@launch
            if (race.isConnected(mac)) return@launch
            try {
                delay(350L)
                if (!appForeground) return@launch
                race.ensureConnected(mac)
                emitEvent("bluez_connected", JSONObject().put("address", mac))
                syncKeepAwakeState(connectedOverride = true)
            } catch (_: Exception) {
            }
        }
    }

    fun releaseRfcomm() {
        race.release()
        android.util.Log.i("JblRace", "Released RFCOMM cleanly on background")
    }

    fun shutdown() {
        JblNotifications.onReleaseRequested = null
        stopFindPing()
        synchronized(sleepLock) {
            sleepJob?.cancel()
            sleepDeadlineMs = 0L
            sleepTotalSecs = 0
        }
        audioStreamActive.set(false)
        audioStreamJob?.cancel()
        vgJob?.cancel()
        updateJob?.cancel()
        JblKeepAwakeService.sync(context, false)
        race.release()
        scope.cancel()
    }

    fun subscribeEvents() {
        scope.launch {
            emitEvent("snapshot", buildEventSnapshot())
            val upd = getAppUpdateState()
            val st = upd.optString("status", "idle")
            if (st == "available" || st == "downloading" || st == "ready") {
                emitEvent("app_update", upd)
            }
        }
    }

    fun unsubscribeEvents() {
        // Event listeners are driven by WebView lifecycle
    }

    fun subscribeAudioStream() {
        audioStreamActive.set(true)
        if (audioStreamJob?.isActive == true) return
        audioStreamJob = scope.launch {
            while (isActive && audioStreamActive.get()) {
                pushAudioFrame(buildAudioStatus().toString())
                delay(1200L)
            }
        }
    }

    fun unsubscribeAudioStream() {
        audioStreamActive.set(false)
        audioStreamJob?.cancel()
        audioStreamJob = null
    }

    fun handle(method: String, rawPath: String, bodyStr: String?): Pair<Int, String> {
        val path = rawPath.substringBefore("?")
        val query = rawPath.substringAfter("?", "")
        val body = if (!bodyStr.isNullOrBlank()) {
            try { JSONObject(bodyStr) } catch (_: Exception) { JSONObject() }
        } else JSONObject()

        return try {
            when (method.uppercase()) {
                "GET" -> handleGet(path, query)
                "POST" -> handlePost(path, body)
                "DELETE" -> handleDelete(path)
                else -> 405 to errJson("Unsupported method: $method", "bad_method")
            }
        } catch (e: BluetoothBridgeException) {
            val obj = JSONObject()
                .put("ok", false)
                .put("error", e.message ?: "Bluetooth error")
                .put("error_code", e.errorCode)
            if (e.errorCode == "not_found") obj.put("devices_hint", true)
            if (e.deviceMac != null) {
                obj.put("device", JSONObject().put("address", e.deviceMac).put("name", e.deviceName ?: "JBL Tune 770NC"))
            }
            503 to obj.toString()
        } catch (e: IllegalArgumentException) {
            400 to errJson(e.message ?: "Invalid request", "bad_request")
        } catch (e: Exception) {
            503 to errJson(e.message ?: "Bluetooth error", "bt_error")
        }
    }

    private fun handleGet(path: String, query: String): Pair<Int, String> = when (path) {
        "/api/status" -> 200 to getStatus().toString()
        "/api/eq" -> {
            val slot = Regex("(?:^|&)slot=(\\d+)").find(query)?.groupValues?.get(1)?.toIntOrNull()
            200 to getEq(slot).toString()
        }
        "/api/config" -> 200 to getConfigResponse().toString()
        "/api/bluetooth/devices" -> 200 to getBluetoothDevices().toString()
        "/api/audio-status" -> 200 to buildAudioStatus().toString()
        "/api/find-ping" -> 200 to JSONObject().put("ok", true).put("find_ping", getFindPingState()).toString()
        "/api/volume-guard" -> 200 to JSONObject().put("ok", true).put("volume_guard", getVolumeGuardState()).toString()
        "/api/app-update" -> 200 to getAppUpdateState().toString()
        else -> 404 to errJson("Unknown GET route: $path", "not_found")
    }

    private fun handleDelete(path: String): Pair<Int, String> = when (path) {
        "/api/sleep-timer" -> 200 to cancelSleepTimer().toString()
        "/api/find-ping" -> 200 to stopFindPing().toString()
        else -> 404 to errJson("Unknown DELETE route: $path", "not_found")
    }

    private fun handlePost(path: String, body: JSONObject): Pair<Int, String> = when (path) {
        "/api/anc" -> 200 to setAnc(body.optString("mode", "on")).toString()
        "/api/ambient-level" -> {
            val lvl = body.optInt("level", 0).coerceIn(-10, 10)
            race.setAmbientLevel(resolveAddress(), lvl)
            synchronized(stateLock) { liveState["ambient_level"] = lvl }
            200 to JSONObject().put("ok", true).put("ambient_level", lvl).toString()
        }
        "/api/voiceaware" -> {
            val en = body.optBoolean("enabled", true)
            val lvl = if (body.has("level") && !body.isNull("level")) body.optString("level").takeIf { it in JblRaceClient.VOICEAWARE_LEVELS } else null
            race.setVoiceAware(resolveAddress(), en, lvl)
            val curLvl = synchronized(stateLock) {
                @Suppress("UNCHECKED_CAST")
                (liveState["voiceaware"] as? Map<String, Any?>)?.get("level") as? String
            } ?: "low"
            val effLvl = lvl ?: curLvl
            synchronized(stateLock) { liveState["voiceaware"] = mapOf("enabled" to en, "level" to effLvl) }
            200 to JSONObject().put("ok", true)
                .put("voiceaware", JSONObject().put("enabled", en).put("level", effLvl))
                .toString()
        }
        "/api/smart-av" -> {
            val mode = body.optString("mode", "audio")
            race.setSmartAv(resolveAddress(), mode)
            val p = JblRaceClient.SMART_AV_PRESETS.getValue(mode)
            val avObj = JSONObject().put("mode", mode).put("aac", p[0]).put("sbc", p[1]).put("latency", p[2]).put("latency2", p[3])
            synchronized(stateLock) { liveState["smart_av"] = mapOf("mode" to mode, "aac" to p[0], "sbc" to p[1], "latency" to p[2], "latency2" to p[3]) }
            200 to JSONObject().put("ok", true).put("smart_av", avObj).toString()
        }
        "/api/balance" -> {
            val en = body.optBoolean("enabled", false)
            val off = body.optInt("offset", 0)
            val clamped = (JblRaceClient.BALANCE_CENTER + off).coerceIn(JblRaceClient.BALANCE_MIN, JblRaceClient.BALANCE_MAX)
            val realOff = clamped - JblRaceClient.BALANCE_CENTER
            race.setLrBalance(resolveAddress(), en, realOff)
            synchronized(stateLock) { liveState["balance"] = mapOf("enabled" to en, "offset" to realOff, "level" to clamped) }
            200 to JSONObject().put("ok", true).put(
                "balance",
                JSONObject().put("enabled", en).put("offset", realOff).put("level", clamped)
            ).toString()
        }
        "/api/eq" -> 200 to setEq(body).toString()
        "/api/assistant" -> {
            val mode = body.optString("mode", "native")
            race.setAssistant(resolveAddress(), mode)
            synchronized(stateLock) { liveState["assistant"] = mode }
            200 to JSONObject().put("ok", true).put("assistant", mode).toString()
        }
        "/api/voice-prompts" -> {
            val mode = body.optString("mode", "voice")
            race.setVoicePrompts(resolveAddress(), mode)
            synchronized(stateLock) { liveState["voice_prompts"] = mode }
            200 to JSONObject().put("ok", true).put("voice_prompts", mode).toString()
        }
        "/api/le-audio" -> {
            val en = body.optBoolean("enabled", false)
            race.setLeAudio(resolveAddress(), en)
            synchronized(stateLock) { liveState["le_audio"] = en }
            200 to JSONObject().put("ok", true).put("le_audio", en).put("note", "Headset may reboot/reconnect.").toString()
        }
        "/api/max-volume" -> {
            val en = body.optBoolean("enabled", false)
            race.setMaxVolume(resolveAddress(), en)
            synchronized(stateLock) { liveState["max_volume"] = en }
            200 to JSONObject().put("ok", true).put("max_volume", en).toString()
        }
        "/api/auto-off" -> {
            val en = body.optBoolean("enabled", true)
            val mins = body.optInt("minutes", 30).coerceIn(1, 1080)
            race.setAutoOff(resolveAddress(), en, mins)
            synchronized(stateLock) { liveState["auto_off"] = mapOf("enabled" to en, "minutes" to mins, "seconds" to mins * 60) }
            prefs.edit().putBoolean("auto_off_enabled", en).putInt("auto_off_seconds", mins * 60).apply()
            200 to JSONObject().put("ok", true).put(
                "auto_off",
                JSONObject().put("enabled", en).put("minutes", mins).put("seconds", mins * 60)
            ).toString()
        }
        "/api/shutdown" -> 200 to shutdownHeadset().toString()
        "/api/sleep-timer" -> {
            val mins = body.optDouble("minutes", 15.0)
            val pause = body.optBoolean("pause_media", true)
            200 to startSleepTimer(mins, pause).toString()
        }
        "/api/find-ping" -> {
            val dur = body.optDouble("duration_seconds", 20.0)
            val ramp = body.optBoolean("ramp", true)
            200 to startFindPing(dur, ramp).toString()
        }
        "/api/find-ping/stop" -> 200 to stopFindPing().toString()
        "/api/volume-guard/reset" -> 200 to resetVolumeGuard().toString()
        "/api/volume-guard/test" -> 200 to triggerVolumeGuardTest().toString()
        "/api/scene" -> 200 to applyScene(body).toString()
        "/api/config" -> 200 to updateConfig(body).toString()
        "/api/app-update/check" -> 200 to checkAppUpdate(notifyIfAvailable = false).toString()
        "/api/app-update/install" -> 200 to startInAppUpdate().toString()
        "/api/bluetooth/scan" -> 200 to getBluetoothDevices().toString()
        "/api/bluetooth/connect" -> {
            val rawAddr = if (body.has("address") && !body.isNull("address")) body.optString("address") else ""
            val mac = rawAddr.ifBlank { resolveAddress() }.uppercase()
            if (body.optBoolean("persist", true)) {
                selectedMac = mac
                updateConfig(JSONObject().put("address", mac))
            }
            manualHandoffPc = false
            activeHostId = "phone"
            activeHostName = localPhoneName()
            activeHostKind = "phone"
            race.ensureConnected(mac)
            200 to getStatus().toString()
        }
        "/api/bluetooth/disconnect" -> {
            race.release()
            synchronized(stateLock) { liveState["connected"] = false }
            200 to JSONObject().put("ok", true).put("address", selectedMac ?: JSONObject.NULL).toString()
        }
        "/api/adb/force-stop" -> 200 to JSONObject().put("ok", true).put("message", "Running natively on Android").toString()
        "/api/bridge/reclaim" -> {
            race.release()
            postLanBridge("/api/handoff/to-phone", JSONObject().put("address", selectedMac ?: JSONObject.NULL).put("disconnect", true))
            try { Thread.sleep(300L) } catch (_: InterruptedException) {}
            manualHandoffPc = false
            activeHostId = "phone"
            activeHostName = localPhoneName()
            activeHostKind = "phone"
            race.ensureConnected(resolveAddress())
            200 to getStatus().toString()
        }
        "/api/handoff/to-pc" -> 200 to handoffToPc(body).toString()
        "/api/handoff/to-phone" -> 200 to handoffToPhone(body).toString()
        "/api/hosts/add" -> 200 to addHost(body).toString()
        "/api/hosts/remove" -> 200 to removeHost(body).toString()
        "/api/audio/switch-sink" -> 200 to getBluetoothDevices().put("sink", "android").toString()
        else -> 404 to errJson("Unknown POST route: $path", "not_found")
    }

    private fun resolveAddress(): String {
        val mac = race.findJblAddress(selectedMac)
            ?: throw BluetoothBridgeException(
                "not_found",
                "No paired JBL Tune 770NC found in Android Bluetooth settings."
            )
        if (selectedMac == null) selectedMac = mac
        return mac
    }

    private fun getStatus(): JSONObject {
        val mac = resolveAddress()
        if (!appForeground && !race.isConnected(mac)) {
            throw BluetoothBridgeException("not_connected", "Paused in background.", deviceMac = mac)
        }
        val ancRes = race.getAncMode(mac)
        val ancKey = ancRes?.key ?: "on"
        val amb = race.getAmbientLevel(mac)
        val bat = race.getBattery(mac)
        val eqSlot = race.getEqSlot(mac) ?: 0
        val eqCurve = race.getEqCurve(mac, eqSlot)
        val (vaEn, vaLvl) = race.getVoiceAware(mac)
        val sav = race.getSmartAv(mac)
        val (balEn, balOff, balLvl) = race.getLrBalance(mac)
        val ai = race.getAssistant(mac)
        val vp = race.getVoicePrompts(mac)
        val le = race.getLeAudio(mac)
        val mv = race.getMaxVolume(mac)
        val (aoEn, aoMin) = race.getAutoOff(mac)
        val colId = race.getDeviceColor(mac)
        val (serial, hwVer) = race.getSerialNumber(mac)

        JblNotifications.updateStatus(context, bat, ancKey)
        handleAncTransition(ancKey, source = "sync", initializeOnly = true)

        val eqJson = JSONObject()
            .put("enabled", eqSlot != 0)
            .put("index", eqSlot)
            .put("preset", if (eqSlot == 0) "off" else eqCurve.preset)
            .put("nvkey", eqCurve.uiNvKeyHex)
            .put("coef_nvkey", eqCurve.coefNvKeyHex)
            .put("has_data", eqCurve.hasData)
            .put("bands", bandsToJson(eqCurve.bands))

        synchronized(stateLock) {
            liveState["ok"] = true
            liveState["connected"] = true
            liveState["demo"] = false
            liveState["address"] = mac
            liveState["battery"] = bat
            liveState["anc"] = ancKey
            liveState["ambient_level"] = amb
            liveState["voiceaware"] = mapOf("enabled" to vaEn, "level" to vaLvl)
            liveState["smart_av"] = sav
            liveState["balance"] = mapOf("enabled" to balEn, "offset" to balOff, "level" to balLvl)
            liveState["eq_slot"] = eqSlot
            liveState["eq_preset"] = if (eqSlot == 0) "off" else eqCurve.preset
            liveState["assistant"] = ai
            liveState["voice_prompts"] = vp
            liveState["le_audio"] = le
            liveState["max_volume"] = mv
            liveState["auto_off"] = mapOf("enabled" to aoEn, "minutes" to aoMin, "seconds" to aoMin * 60)
            prefs.edit().putBoolean("auto_off_enabled", aoEn).putInt("auto_off_seconds", aoMin * 60).apply()
            liveState["color_id"] = colId
            liveState["serial"] = serial
            liveState["hw_version"] = hwVer
        }

        syncKeepAwakeState(connectedOverride = true)
        return JSONObject()
            .put("ok", true)
            .put("connected", true)
            .put("demo", false)
            .put("address", mac)
            .put("battery", bat ?: JSONObject.NULL)
            .put("anc", ancKey)
            .put("ambient_level", amb)
            .put("voiceaware", JSONObject().put("enabled", vaEn).put("level", vaLvl))
            .put("smart_av", JSONObject(sav))
            .put("balance", JSONObject().put("enabled", balEn).put("offset", balOff).put("level", balLvl))
            .put("eq", eqJson)
            .put("assistant", ai)
            .put("voice_prompts", vp)
            .put("le_audio", le)
            .put("max_volume", mv)
            .put("auto_off", JSONObject().put("enabled", aoEn).put("minutes", aoMin).put("seconds", aoMin * 60))
            .put("sleep_timer", getSleepTimerState())
            .put("find_ping", getFindPingState())
            .put("volume_guard", getVolumeGuardState())
            .put("bluez_watchdog", false)
            .put("keep_awake_connected", readConfigObject().optBoolean("keep_awake_connected", true))
            .put("color_id", colId ?: JSONObject.NULL)
            .put("serial", serial ?: JSONObject.NULL)
            .put("hw_version", hwVer ?: JSONObject.NULL)
            .put("active_audio_host", currentHostSummary())
    }

    private fun setAnc(mode: String): JSONObject {
        if (mode !in JblRaceClient.ANC_WRITES) {
            throw IllegalArgumentException("Invalid ANC mode: $mode")
        }
        val mac = resolveAddress()
        val res = race.setAncMode(mac, mode, verify = true)
        val effMode = res.actualMode ?: mode
        synchronized(stateLock) { liveState["anc"] = effMode }
        JblNotifications.updateStatus(context, null, effMode)
        handleAncTransition(effMode, source = "ui", initializeOnly = false)
        return JSONObject()
            .put("ok", res.ok)
            .put("mode", effMode)
            .put("requested", mode)
            .put("actual_mode", res.actualMode ?: JSONObject.NULL)
    }

    private fun getEq(slotOverride: Int?): JSONObject {
        val mac = resolveAddress()
        val c = race.getEqCurve(mac, slotOverride)
        return JSONObject()
            .put("ok", true)
            .put("enabled", c.slot != 0)
            .put("index", c.slot)
            .put("preset", c.preset)
            .put("nvkey", c.uiNvKeyHex)
            .put("coef_nvkey", c.coefNvKeyHex)
            .put("has_data", c.hasData)
            .put("bypassed", c.bypassed)
            .put("bands", bandsToJson(c.bands))
    }

    private fun parseDoubleArray(arr: JSONArray?): List<Double>? {
        if (arr == null || arr.length() == 0) return null
        return List(arr.length()) { i -> arr.optDouble(i, 0.0) }
    }

    private fun setEq(body: JSONObject): JSONObject {
        val mac = resolveAddress()
        val enabled = body.optBoolean("enabled", true)
        val rawPreset = PeqDsp.normalizePresetName(body.optString("preset", "studio"))
        val hasBands = body.has("bands") && !body.isNull("bands") && (body.optJSONArray("bands")?.length() ?: 0) > 0
        val hasGains = body.has("gains") && !body.isNull("gains") && (body.optJSONArray("gains")?.length() ?: 0) > 0
        val idxOverride = if (body.has("index") && !body.isNull("index")) body.optInt("index") else null

        val slot = when {
            idxOverride != null && !hasBands && !hasGains && rawPreset !in PeqDsp.OFFICIAL_PRESETS -> idxOverride
            !enabled || rawPreset == "off" -> 0
            rawPreset == "slot1" || rawPreset == "1" -> 1
            else -> PeqDsp.APP_SLOT
        }

        val save = body.optBoolean("save", true)
        eqWriting = true
        try {
            val eqObj: JSONObject
            var opOk = true
            if (slot == PeqDsp.APP_SLOT) {
                val bands: List<EqBand>?
                val presetName: String
                val catId: Int
                val plId: Int
                if (hasBands || hasGains) {
                    val rawBandsList = body.optJSONArray("bands")?.let { arr ->
                        List(arr.length()) { i ->
                            val o = arr.getJSONObject(i)
                            val fc = o.optDouble("freq", PeqDsp.STANDARD_FREQS.getOrElse(i) { 1000.0 })
                            val q = o.optDouble("q", 1.0)
                            EqBand(
                                enable = o.optBoolean("enable", true),
                                type = o.optInt("type", 2),
                                freq = fc,
                                gain = o.optDouble("gain", 0.0),
                                q = q,
                                bw = o.optDouble("bw", fc / q)
                            )
                        }
                    }
                    bands = PeqDsp.normalizeBands(
                        bands = rawBandsList,
                        freqs = parseDoubleArray(body.optJSONArray("freqs")),
                        gains = parseDoubleArray(body.optJSONArray("gains")),
                        qs = parseDoubleArray(body.optJSONArray("q"))
                    )
                    val identified = PeqDsp.identifyPreset(bands, slot)
                    presetName = identified
                    val spec = PeqDsp.OFFICIAL_PRESETS[identified]
                    catId = spec?.category ?: 104
                    plId = spec?.payloadId ?: 104
                } else if (rawPreset in PeqDsp.OFFICIAL_PRESETS) {
                    val spec = PeqDsp.OFFICIAL_PRESETS.getValue(rawPreset)
                    bands = PeqDsp.normalizeBands(freqs = PeqDsp.STANDARD_FREQS, gains = spec.gains, qs = List(10) { 1.0 })
                    presetName = rawPreset
                    catId = spec.category
                    plId = spec.payloadId
                } else {
                    bands = null
                    presetName = rawPreset
                    catId = 104
                    plId = 104
                }

                if (bands != null) {
                    val res = race.applyCustomEq(mac, bands, presetName, catId, plId, slot, save, activate = true)
                    opOk = res.ok
                    eqObj = JSONObject()
                        .put("enabled", true)
                        .put("index", slot)
                        .put("preset", res.preset)
                        .put("nvkey", res.uiNvKeyHex)
                        .put("coef_nvkey", res.coefNvKeyHex)
                        .put("peak_db", res.peakDb)
                        .put("has_data", res.bands.isNotEmpty())
                        .put("saved", save)
                        .put("bands", bandsToJson(res.bands))
                } else {
                    val rep = race.setEqSlot(mac, slot)
                    opOk = rep != null
                    Thread.sleep(80L)
                    val curve = race.getEqCurve(mac, slot)
                    eqObj = JSONObject()
                        .put("enabled", true)
                        .put("index", slot)
                        .put("preset", curve.preset)
                        .put("nvkey", curve.uiNvKeyHex)
                        .put("coef_nvkey", curve.coefNvKeyHex)
                        .put("has_data", curve.hasData)
                        .put("saved", save)
                        .put("bands", bandsToJson(curve.bands))
                }
            } else if (slot == 0) {
                val rep = race.setEqSlot(mac, 0)
                opOk = rep != null
                val keys = race.peqNvKeys(mac, PeqDsp.APP_SLOT)
                eqObj = JSONObject()
                    .put("enabled", false)
                    .put("index", 0)
                    .put("preset", "off")
                    .put("nvkey", "0x%04X".format(keys.ui))
                    .put("coef_nvkey", "0x%04X".format(keys.coef))
                    .put("has_data", true)
                    .put("saved", true)
                    .put("bands", bandsToJson(PeqDsp.normalizeBands(gains = List(10) { 0.0 })))
            } else {
                val rep = race.setEqSlot(mac, slot)
                opOk = rep != null
                Thread.sleep(80L)
                val curve = race.getEqCurve(mac, slot)
                eqObj = JSONObject()
                    .put("enabled", true)
                    .put("index", slot)
                    .put("preset", curve.preset)
                    .put("nvkey", curve.uiNvKeyHex)
                    .put("coef_nvkey", curve.coefNvKeyHex)
                    .put("has_data", curve.hasData)
                    .put("saved", true)
                    .put("bands", bandsToJson(curve.bands))
            }
            synchronized(stateLock) {
                liveState["eq_slot"] = eqObj.optInt("index")
                liveState["eq_preset"] = eqObj.optString("preset")
            }
            if (save && opOk) {
                emitEvent("eq", JSONObject().put("eq", eqObj))
            }
            return JSONObject().put("ok", opOk).put("eq", eqObj)
        } finally {
            eqWriting = false
        }
    }

    private fun applyScene(patch: JSONObject): JSONObject {
        val mac = resolveAddress()
        val appliedKeys = JSONArray()
        var eqObj: JSONObject? = null
        var ancChangedTo: String? = null

        val ancTarget = patch.optString("anc", "").ifBlank { null }
        if (ancTarget != null && ancTarget in JblRaceClient.ANC_WRITES) {
            race.setAncMode(mac, ancTarget, verify = (ancTarget == "talkthru"))
            synchronized(stateLock) { liveState["anc"] = ancTarget }
            JblNotifications.updateStatus(context, null, ancTarget)
            appliedKeys.put("anc")
            ancChangedTo = ancTarget
        }

        if (patch.has("vaOn") || patch.has("va") || patch.has("voiceaware")) {
            val nested = patch.optJSONObject("voiceaware")
            val vaEn = nested?.optBoolean("enabled", true) ?: patch.optBoolean("vaOn", true)
            val vaLvl = (nested?.optString("level", "") ?: patch.optString("va", "")).takeIf { it in JblRaceClient.VOICEAWARE_LEVELS }
            race.setVoiceAware(mac, vaEn, vaLvl)
            synchronized(stateLock) { liveState["voiceaware"] = mapOf("enabled" to vaEn, "level" to (vaLvl ?: "low")) }
            appliedKeys.put("voiceaware")
        }

        if (patch.has("maxVol") || patch.has("max_volume")) {
            val mv = if (patch.has("maxVol")) patch.optBoolean("maxVol") else patch.optBoolean("max_volume")
            race.setMaxVolume(mac, mv)
            synchronized(stateLock) { liveState["max_volume"] = mv }
            appliedKeys.put("max_volume")
        }

        if (patch.has("apoOn") || patch.has("apo")) {
            val curApo = synchronized(stateLock) {
                @Suppress("UNCHECKED_CAST")
                (liveState["auto_off"] as? Map<String, Any?>)
            }
            val apoEn = patch.optBoolean("apoOn", (curApo?.get("enabled") as? Boolean) ?: true)
            val mins = patch.optInt("apo", (curApo?.get("minutes") as? Int) ?: 30).coerceIn(1, 1080)
            race.setAutoOff(mac, apoEn, mins)
            synchronized(stateLock) { liveState["auto_off"] = mapOf("enabled" to apoEn, "minutes" to mins, "seconds" to mins * 60) }
            appliedKeys.put("auto_off")
        }

        val promptsTarget = patch.optString("prompts", "").ifBlank { null }
        if (promptsTarget != null && promptsTarget in listOf("voice", "tone", "off")) {
            race.setVoicePrompts(mac, promptsTarget)
            synchronized(stateLock) { liveState["voice_prompts"] = promptsTarget }
            appliedKeys.put("voice_prompts")
        }

        if (patch.has("balOn") || patch.has("bal")) {
            val balEn = patch.optBoolean("balOn", false)
            val off = patch.optInt("bal", 0)
            race.setLrBalance(mac, balEn, off)
            appliedKeys.put("balance")
        }

        if (patch.has("eq")) {
            val eqVal = patch.opt("eq")
            val eqBody = when (eqVal) {
                is JSONObject -> eqVal
                is String -> {
                    val key = PeqDsp.normalizePresetName(eqVal)
                    JSONObject().put("enabled", key != "off").put("preset", key).put("save", true)
                }
                else -> null
            }
            if (eqBody != null) {
                val res = setEq(eqBody)
                eqObj = res.optJSONObject("eq")
                appliedKeys.put("eq")
            }
        }

        val avTarget = patch.optString("av", "").ifBlank { patch.optString("smart_av", "").ifBlank { null } }
        if (avTarget != null && avTarget in JblRaceClient.SMART_AV_PRESETS) {
            race.setSmartAv(mac, avTarget)
            appliedKeys.put("smart_av")
        }

        if (ancChangedTo != null) {
            handleAncTransition(ancChangedTo, source = "ui", initializeOnly = false)
        }

        return JSONObject()
            .put("ok", true)
            .put("eq", eqObj ?: JSONObject.NULL)
            .put("applied_keys", appliedKeys)
    }

    private fun readConfigObject(): JSONObject {
        val defaults = JSONObject()
            .put("address", selectedMac ?: JSONObject.NULL)
            .put("auto_poll_seconds", 15)
            .put("auto_reconnect", true)
            .put("auto_update", true)
            .put("bluez_dbus_watchdog", false)
            .put("low_battery_alert", true)
            .put("low_battery_threshold", 20)
            .put("reapply_scene_on_reconnect", false)
            .put("startup_scene", JSONObject.NULL)
            .put("active_scene", JSONObject.NULL)
            .put("auto_pause_talkthru", true)
            .put("keep_awake_connected", true)
            .put("volume_guard_enabled", true)
            .put("volume_guard_threshold", 75)
            .put("volume_guard_minutes", 60)
            .put("custom_scenes", JSONArray())
            .put("multipoint_devices", JSONArray())
            .put("pc_bridge_url", "")
        val savedStr = prefs.getString("config_json", null)
        if (!savedStr.isNullOrBlank()) {
            try {
                val saved = JSONObject(savedStr)
                val keys = saved.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    defaults.put(k, saved.get(k))
                }
            } catch (_: Exception) {
            }
        }
        if ((defaults.isNull("address") || defaults.optString("address").isBlank()) && selectedMac != null) {
            defaults.put("address", selectedMac)
        }
        return defaults
    }

    private fun getConfigResponse(): JSONObject {
        val cfg = readConfigObject()
        return JSONObject()
            .put("ok", true)
            .put("config", cfg)
            .put("effective_address", selectedMac ?: JSONObject.NULL)
            .put("cli_address_override", false)
            .put("config_path", "android:SharedPreferences")
            .put(
                "capabilities",
                JSONObject()
                    .put("bluetoothctl", false)
                    .put("notify_send", true)
                    .put("adb", false)
                    .put("gdbus", false)
                    .put("pactl", false)
                    .put("pw_play", false)
                    .put("playerctl", false)
                    .put("bluez_watchdog_active", false)
                    .put("android", true)
            )
    }

    private fun updateConfig(patch: JSONObject): JSONObject {
        val cfg = readConfigObject()
        val keys = patch.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val v = patch.get(k)
            cfg.put(k, v)
            if (k == "address") {
                val addr = if (v == JSONObject.NULL) null else v.toString().trim().uppercase().ifBlank { null }
                selectedMac = addr
                cfg.put("address", addr ?: JSONObject.NULL)
            }
        }
        prefs.edit().putString("config_json", cfg.toString()).apply()
        syncKeepAwakeState()
        emitEvent("volume_guard", JSONObject().put("volume_guard", getVolumeGuardState()))
        return getConfigResponse()
    }

    @SuppressLint("MissingPermission")
    private fun isBluetoothDeviceConnected(dev: BluetoothDevice): Boolean {
        if (race.isConnected(dev.address)) return true
        val acl = try {
            val m = BluetoothDevice::class.java.getMethod("isConnected")
            (m.invoke(dev) as? Boolean) == true
        } catch (_: Exception) {
            false
        }
        if (acl) return true
        return try {
            val bm = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
            bm?.getConnectedDevices(BluetoothProfile.GATT)?.any { it.address.equals(dev.address, ignoreCase = true) } == true
        } catch (_: Exception) {
            false
        }
    }

    @SuppressLint("MissingPermission")
    private fun isBluetoothBondedAndConnected(mac: String): Boolean {
        if (race.isConnected(mac)) return true
        val bt = adapter ?: return false
        val dev = try { bt.getRemoteDevice(mac) } catch (_: Exception) { return false }
        if (isBluetoothDeviceConnected(dev)) return true
        return try {
            bt.getProfileConnectionState(BluetoothProfile.A2DP) == BluetoothProfile.STATE_CONNECTED
        } catch (_: Exception) {
            false
        }
    }

    private fun currentHostSummary(): JSONObject = JSONObject()
        .put("id", activeHostId)
        .put("name", activeHostName)
        .put("kind", activeHostKind)

    private fun classifyBondedHost(name: String, majorClass: Int?, uuidStrs: List<String>, connected: Boolean): Pair<String, Boolean>? {
        val low = name.lowercase()
        val hasAudioSrcOrHf = uuidStrs.any { it.contains("0000110a") || it.contains("0000111f") }
        val hasSerialOrPan = uuidStrs.any { it.contains("00001115") || it.contains("00001116") }
        val isComputer = majorClass == BluetoothClass.Device.Major.COMPUTER ||
            Regex("\\b(pc|laptop|desktop|notebook|linux|ubuntu|arch|fedora|windows|macbook|imac|thinkpad|ideapad|xps)\\b").containsMatchIn(low) ||
            hasSerialOrPan
        if (isComputer) return "pc" to true
        if (Regex("\\b(ipad|tablet|tab)\\b").containsMatchIn(low)) return "tablet" to false
        val isPhone = majorClass == BluetoothClass.Device.Major.PHONE ||
            hasAudioSrcOrHf ||
            Regex("\\b(phone|iphone|pixel|galaxy|oneplus|vivo|xiaomi|redmi|oppo|realme|poco|nothing)\\b").containsMatchIn(low)
        if (isPhone) return "phone" to false
        // Also surface any actively connected non-JBL Bluetooth device (e.g., speaker, watch, second headset)
        if (connected) {
            val kind = when (majorClass) {
                BluetoothClass.Device.Major.WEARABLE -> "watch"
                BluetoothClass.Device.Major.AUDIO_VIDEO -> "audio"
                else -> "phone"
            }
            return kind to false
        }
        return null
    }

    private fun buildHostsList(headsetConnected: Boolean, bondedHosts: List<JSONObject> = emptyList()): JSONArray {
        val arr = JSONArray()
        val cfg = readConfigObject()
        val savedCustom = cfg.optJSONArray("multipoint_devices") ?: JSONArray()
        val seenNames = HashSet<String>()

        val phoneName = localPhoneName()
        val phoneActive = !manualHandoffPc && (activeHostId == "phone" || headsetConnected)
        arr.put(
            JSONObject()
                .put("id", "phone")
                .put("name", phoneName)
                .put("kind", "phone")
                .put("is_pc", false)
                .put("active", phoneActive || (!manualHandoffPc && activeHostId == "phone"))
                .put("connected", headsetConnected)
                .put("removable", false)
                .put("subtitle", if (phoneActive) "Audio & controls active" else if (headsetConnected) "Controls ready · Standby" else "Disconnected")
                .put("source", "android")
        )
        seenNames.add(phoneName.lowercase())

        for (bh in bondedHosts) {
            val bname = bh.optString("name", "").trim()
            if (bname.isEmpty() || bname.lowercase() in seenNames) continue
            seenNames.add(bname.lowercase())
            val bid = bh.optString("id")
            val bkind = bh.optString("kind", "phone")
            val isPc = bh.optBoolean("is_pc", false)
            val bConn = bh.optBoolean("connected_to_phone", false)
            val isAct = (manualHandoffPc && (activeHostId == bid || (isPc && activeHostId == "pc"))) ||
                (!manualHandoffPc && activeHostId == bid)
            val kindLbl = when (bkind) {
                "pc", "laptop" -> "PC"
                "tablet" -> "Tablet"
                "watch" -> "Watch"
                "audio" -> "Bluetooth audio"
                else -> "Phone"
            }
            arr.put(
                JSONObject()
                    .put("id", bid)
                    .put("name", bname)
                    .put("kind", if (bkind == "pc") "pc" else if (bkind == "tablet") "tablet" else if (bkind == "laptop") "laptop" else "phone")
                    .put("is_pc", isPc)
                    .put("active", isAct)
                    .put("connected", bConn)
                    .put("removable", false)
                    .put("address", bh.optString("address", ""))
                    .put("subtitle", if (isAct) "Active audio · Handed off" else if (bConn) "$kindLbl · Connected" else "$kindLbl · Paired · Ready to switch")
                    .put("source", "bluetooth")
            )
        }

        val pcUrl = cfg.optString("pc_bridge_url", "").trim()
        var hasPcEntry = bondedHosts.any { it.optBoolean("is_pc", false) }
        for (i in 0 until savedCustom.length()) {
            val item = savedCustom.optJSONObject(i) ?: continue
            val cname = item.optString("name", "").trim()
            if (cname.isEmpty() || cname.lowercase() in seenNames) continue
            seenNames.add(cname.lowercase())
            val ckind = item.optString("kind", "phone").lowercase()
            val isPc = ckind == "pc" || ckind == "laptop"
            if (isPc) hasPcEntry = true
            val cid = item.optString("id", "custom:$i")
            val isAct = manualHandoffPc && (activeHostId == cid || (isPc && activeHostId == "pc"))
            val kindLbl = when (ckind) {
                "tablet" -> "Tablet"
                "laptop", "pc" -> "PC"
                else -> "Phone"
            }
            arr.put(
                JSONObject()
                    .put("id", cid)
                    .put("name", cname)
                    .put("kind", ckind)
                    .put("is_pc", isPc)
                    .put("active", isAct)
                    .put("connected", true)
                    .put("removable", true)
                    .put("subtitle", if (isAct) "Active audio · Handed off" else "$kindLbl · Saved device")
                    .put("source", "saved")
            )
        }
        if (pcUrl.isNotEmpty() && !hasPcEntry) {
            val pcAct = manualHandoffPc || activeHostId == "pc"
            arr.put(
                JSONObject()
                    .put("id", "pc")
                    .put("name", "Linux PC ($pcUrl)")
                    .put("kind", "pc")
                    .put("is_pc", true)
                    .put("active", pcAct)
                    .put("connected", true)
                    .put("removable", false)
                    .put("subtitle", if (pcAct) "Active audio · Handed off" else "PC · Bridge linked")
                    .put("source", "bridge")
            )
        }
        return arr
    }

    @SuppressLint("MissingPermission")
    private fun getBluetoothDevices(): JSONObject {
        val devsArr = JSONArray()
        val bondedHostObjs = ArrayList<JSONObject>()
        val phonesArr = JSONArray()
        var bondedCount = 0
        var anyHeadsetConnected = false
        val bonded = try { adapter?.bondedDevices ?: emptySet() } catch (_: SecurityException) { emptySet() }
        val sortedBonded = bonded.sortedByDescending {
            try { isBluetoothDeviceConnected(it) } catch (_: Exception) { false }
        }
        for (d in sortedBonded) {
            val name = try { d.name } catch (_: SecurityException) { null } ?: "Unknown"
            val uuids = try { d.uuids?.map { it.uuid.toString().lowercase() } ?: emptyList() } catch (_: SecurityException) { emptyList() }
            val hasAiroha = uuids.any { it == "00000000-0000-0000-0099-aabbccddeeff" }
            val isTune = hasAiroha || name.contains("Tune 770", ignoreCase = true) || name.contains("770NC", ignoreCase = true)
            val isJbl = isTune || name.contains("JBL", ignoreCase = true)
            val majorClass = try { d.bluetoothClass?.majorDeviceClass } catch (_: SecurityException) { null }
            val conn = try { isBluetoothDeviceConnected(d) } catch (_: Exception) { false }
            val isSelectedHeadset = selectedMac?.equals(d.address, ignoreCase = true) == true
            if (isJbl) {
                if (conn) {
                    bondedCount++
                    anyHeadsetConnected = true
                }
                devsArr.put(
                    JSONObject()
                        .put("address", d.address.uppercase())
                        .put("name", name)
                        .put("paired", true)
                        .put("trusted", true)
                        .put("connected", conn)
                        .put("bredr_connected", conn)
                        .put("battery_pct", if (isSelectedHeadset || selectedMac == null) (synchronized(stateLock) { liveState["battery"] } ?: JSONObject.NULL) else JSONObject.NULL)
                        .put("is_audio", true)
                        .put("has_airoha_uuid", hasAiroha)
                        .put("is_tune_770nc", isTune)
                        .put("is_jbl", true)
                        .put("sink", "android")
                        .put("is_default_sink", conn && (isSelectedHeadset || selectedMac == null))
                )
            } else {
                val classified = classifyBondedHost(name, majorClass, uuids, conn)
                if (classified != null) {
                    val (hKind, hIsPc) = classified
                    val obj = JSONObject()
                        .put("id", "bt:${d.address.uppercase()}")
                        .put("address", d.address.uppercase())
                        .put("name", name)
                        .put("kind", hKind)
                        .put("is_pc", hIsPc)
                        .put("connected_to_phone", conn)
                        .put("source", "bluetooth")
                    bondedHostObjs.add(obj)
                    phonesArr.put(obj)
                }
            }
        }
        val hosts = buildHostsList(anyHeadsetConnected || race.isConnected(), bondedHostObjs)
        val phoneName = localPhoneName()
        return JSONObject()
            .put("ok", true)
            .put("devices", devsArr)
            .put("connected_count", bondedCount)
            .put("selected", selectedMac ?: JSONObject.NULL)
            .put("default_sink", "android")
            .put("adb_attached", false)
            .put("active_host", if (manualHandoffPc) "pc" else "phone")
            .put("active_host_id", activeHostId)
            .put("active_host_name", activeHostName)
            .put("active_host_kind", activeHostKind)
            .put("hosts", hosts)
            .put(
                "pc_host",
                JSONObject().put("name", phoneName).put("connected", anyHeadsetConnected).put("is_active", !manualHandoffPc)
            )
            .put("phones", phonesArr)
    }

    private fun getSleepTimerState(): JSONObject {
        synchronized(sleepLock) {
            val now = System.currentTimeMillis()
            if (sleepDeadlineMs <= 0L || sleepDeadlineMs <= now) {
                return JSONObject()
                    .put("active", false)
                    .put("remaining_seconds", 0)
                    .put("total_seconds", 0)
                    .put("pause_media", sleepPauseMedia)
            }
            val rem = max(0, ceil((sleepDeadlineMs - now) / 1000.0).toInt())
            return JSONObject()
                .put("active", true)
                .put("remaining_seconds", rem)
                .put("total_seconds", sleepTotalSecs)
                .put("pause_media", sleepPauseMedia)
        }
    }

    private fun startSleepTimer(minutes: Double, pauseMedia: Boolean): JSONObject {
        val clamped = minutes.coerceIn(0.05, 720.0)
        val totalSecs = max(1, (clamped * 60.0).roundToInt())
        synchronized(sleepLock) {
            sleepJob?.cancel()
            sleepPauseMedia = pauseMedia
            sleepTotalSecs = totalSecs
            sleepDeadlineMs = System.currentTimeMillis() + totalSecs * 1000L
            sleepJob = scope.launch {
                while (isActive) {
                    val rem = synchronized(sleepLock) { sleepDeadlineMs - System.currentTimeMillis() }
                    if (rem <= 0L) break
                    emitEvent("sleep_timer", JSONObject().put("sleep_timer", getSleepTimerState()))
                    delay(min(1000L, rem))
                }
                if (!isActive) return@launch
                val doPause = synchronized(sleepLock) {
                    sleepDeadlineMs = 0L
                    sleepTotalSecs = 0
                    sleepPauseMedia
                }
                val paused = if (doPause) pauseAndroidMedia() else false
                emitEvent("sleep_timer_fired", JSONObject().put("media_paused", paused))
                try {
                    shutdownHeadset()
                } catch (_: Exception) {
                }
            }
        }
        val st = getSleepTimerState()
        emitEvent("sleep_timer", JSONObject().put("sleep_timer", st))
        return JSONObject().put("ok", true).put("sleep_timer", st)
    }

    private fun cancelSleepTimer(): JSONObject {
        synchronized(sleepLock) {
            sleepJob?.cancel()
            sleepJob = null
            sleepDeadlineMs = 0L
            sleepTotalSecs = 0
        }
        val st = getSleepTimerState()
        emitEvent("sleep_timer", JSONObject().put("sleep_timer", st))
        return JSONObject().put("ok", true).put("sleep_timer", st)
    }

    private fun shutdownHeadset(): JSONObject {
        synchronized(sleepLock) {
            sleepJob?.cancel()
            sleepJob = null
            sleepDeadlineMs = 0L
            sleepTotalSecs = 0
        }
        race.shutDown(resolveAddress())
        synchronized(stateLock) { liveState["connected"] = false }
        JblNotifications.clearStatus(context)
        emitEvent("shutdown", JSONObject().put("disconnected", true))
        emitEvent("connection", JSONObject().put("connected", false).put("reason", "shutdown"))
        emitEvent("sleep_timer", JSONObject().put("sleep_timer", getSleepTimerState()))
        return JSONObject().put("ok", true).put("disconnected", true)
    }

    private fun pauseAndroidMedia(): Boolean {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
        val wasActive = am.isMusicActive
        val now = SystemClock.uptimeMillis()
        am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_MEDIA_PAUSE, 0))
        am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, KeyEvent.KEYCODE_MEDIA_PAUSE, 0))
        return wasActive
    }

    private fun resumeAndroidMedia() {
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return
        val now = SystemClock.uptimeMillis()
        am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_MEDIA_PLAY, 0))
        am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, KeyEvent.KEYCODE_MEDIA_PLAY, 0))
    }

    private fun getFindPingState(): JSONObject {
        synchronized(finderLock) {
            return JSONObject()
                .put("active", pingActive.get())
                .put("elapsed_seconds", finderElapsed)
                .put("total_seconds", finderTotal)
                .put("volume_pct", finderVolumePct)
                .put("target_sink", "android")
                .put("method", finderMethod)
        }
    }

    private fun buildLocatorPcm(): ShortArray {
        val sr = 48000
        val dur = 2.6
        val total = (sr * dur).toInt()
        val pcm = ShortArray(total * 2)
        val pulses = arrayOf(
            doubleArrayOf(0.02, 0.24, 1760.0, 2637.0),
            doubleArrayOf(0.32, 0.54, 2093.0, 3136.0),
            doubleArrayOf(0.62, 0.90, 2637.0, 3520.0),
            doubleArrayOf(1.18, 1.46, 2093.0, 3136.0)
        )
        for ((t0, t1, f0, f1) in pulses) {
            val i0 = max(0, (t0 * sr).toInt())
            val i1 = min(total, (t1 * sr).toInt())
            val span = max(1, i1 - i0)
            val fade = max(1, (0.012 * sr).toInt())
            for (i in i0 until i1) {
                val u = (i - i0).toDouble() / span.toDouble()
                val freq = f0 + (f1 - f0) * u.pow(0.7)
                val env = when {
                    (i - i0) < fade -> (i - i0).toDouble() / fade.toDouble()
                    (i1 - i) < fade -> (i1 - i).toDouble() / fade.toDouble()
                    else -> 1.0
                }
                val t = i.toDouble() / sr.toDouble()
                val v = 0.68 * sin(2.0 * PI * freq * t) + 0.24 * sin(2.0 * PI * (freq * 1.5) * t)
                val s16 = (v * env * 28500.0).toInt().coerceIn(-32767, 32767).toShort()
                pcm[2 * i] = s16
                pcm[2 * i + 1] = s16
            }
        }
        return pcm
    }

    private fun startFindPing(durationSeconds: Double = 20.0, ramp: Boolean = true): JSONObject {
        val dur = durationSeconds.coerceIn(4.0, 60.0)
        stopFindPing()
        pingActive.set(true)

        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
        val origVolIdx = am?.getStreamVolume(AudioManager.STREAM_MUSIC)
        val maxVolIdx = (am?.getStreamMaxVolume(AudioManager.STREAM_MUSIC) ?: 15).coerceAtLeast(1)
        val origPct = if (origVolIdx != null) (origVolIdx * 100) / maxVolIdx else 45

        synchronized(finderLock) {
            finderElapsed = 0
            finderTotal = dur.roundToInt()
            finderVolumePct = origPct.coerceIn(35, 100)
            finderMethod = "a2dp"
        }

        val t = Thread({
            var raceUsed = false
            try {
                val mac = selectedMac
                if (mac != null && race.isConnected(mac)) {
                    raceUsed = race.findMe(mac, enable = true)
                }
            } catch (_: Exception) {
            }
            val pcm = buildLocatorPcm()
            val track = AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build()
                )
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(48000)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                        .build()
                )
                .setBufferSizeInBytes(max(pcm.size * 2, AudioTrack.getMinBufferSize(48000, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT)))
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()

            val t0 = SystemClock.elapsedRealtime()
            val steps = if (ramp) intArrayOf(40, 58, 76, 92) else intArrayOf(75, 75, 75, 75)
            var lastStep = -1
            try {
                track.play()
                while (pingActive.get()) {
                    val elapsedSec = (SystemClock.elapsedRealtime() - t0) / 1000.0
                    if (elapsedSec >= dur) break
                    val stepIdx = min(steps.size - 1, (elapsedSec / max(2.0, dur / steps.size)).toInt())
                    val targetPct = max(origPct, steps[stepIdx]).coerceIn(25, 100)
                    if (stepIdx != lastStep) {
                        lastStep = stepIdx
                        if (am != null) {
                            val idx = ((targetPct / 100.0) * maxVolIdx).roundToInt().coerceIn(1, maxVolIdx)
                            try { am.setStreamVolume(AudioManager.STREAM_MUSIC, idx, 0) } catch (_: SecurityException) {}
                        }
                    }
                    synchronized(finderLock) {
                        finderElapsed = elapsedSec.toInt()
                        finderVolumePct = targetPct
                        finderMethod = if (raceUsed) "race+a2dp" else "a2dp"
                    }
                    emitEvent("find_ping", JSONObject().put("find_ping", getFindPingState()))
                    // Write ~0.4s slices so stop responds promptly
                    val sliceShorts = 48000 * 2 / 3
                    var off = 0
                    while (off < pcm.size && pingActive.get() && (SystemClock.elapsedRealtime() - t0) / 1000.0 < dur) {
                        val cnt = min(sliceShorts, pcm.size - off)
                        track.write(pcm, off, cnt)
                        off += cnt
                    }
                }
            } finally {
                try { track.stop(); track.release() } catch (_: Exception) {}
                if (am != null && origVolIdx != null) {
                    try { am.setStreamVolume(AudioManager.STREAM_MUSIC, origVolIdx, 0) } catch (_: SecurityException) {}
                }
                if (raceUsed) {
                    try { selectedMac?.let { race.findMe(it, enable = false) } } catch (_: Exception) {}
                }
                pingActive.set(false)
                synchronized(finderLock) { finderElapsed = 0 }
                emitEvent("find_ping", JSONObject().put("find_ping", getFindPingState()))
            }
        }, "jbl-find-ping")
        t.isDaemon = true
        t.start()
        pingThread = t

        val st = getFindPingState()
        emitEvent("find_ping", JSONObject().put("find_ping", st))
        return JSONObject().put("ok", true).put("find_ping", st)
    }

    private fun stopFindPing(): JSONObject {
        pingActive.set(false)
        val t = pingThread
        if (t != null && t.isAlive && t !== Thread.currentThread()) {
            try { t.join(1500L) } catch (_: InterruptedException) {}
        }
        pingThread = null
        synchronized(finderLock) { finderElapsed = 0 }
        val st = getFindPingState()
        emitEvent("find_ping", JSONObject().put("find_ping", st))
        return JSONObject().put("ok", true).put("find_ping", st)
    }

    private fun getVolumeGuardState(): JSONObject {
        val cfg = readConfigObject()
        val enabled = cfg.optBoolean("volume_guard_enabled", true)
        val thresh = cfg.optInt("volume_guard_threshold", 75)
        val limitMin = cfg.optInt("volume_guard_minutes", 60)
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
        val cur = am?.getStreamVolume(AudioManager.STREAM_MUSIC) ?: 0
        val maxV = (am?.getStreamMaxVolume(AudioManager.STREAM_MUSIC) ?: 15).coerceAtLeast(1)
        val livePct = (cur * 100) / maxV
        val livePlaying = am?.isMusicActive == true
        synchronized(vgLock) {
            val pct = vgVolPct ?: livePct
            val playing = livePlaying || vgPlaying
            val over = enabled && playing && pct > thresh
            return JSONObject()
                .put("enabled", enabled)
                .put("threshold_pct", thresh)
                .put("limit_minutes", limitMin)
                .put("limit_seconds", limitMin * 60)
                .put("exposure_seconds", vgExposureSecs.roundToInt())
                .put("current_volume_pct", pct)
                .put("playing", playing)
                .put("over_threshold", over)
                .put("alerted", vgAlerted)
                .put("sink", "android")
        }
    }

    private fun resetVolumeGuard(): JSONObject {
        synchronized(vgLock) {
            vgExposureSecs = 0.0
            vgCoolSecs = 0.0
            vgAlerted = false
        }
        val st = getVolumeGuardState()
        emitEvent("volume_guard", JSONObject().put("volume_guard", st))
        return JSONObject().put("ok", true).put("volume_guard", st)
    }

    private fun triggerVolumeGuardTest(): JSONObject {
        val cfg = readConfigObject()
        val thresh = cfg.optInt("volume_guard_threshold", 75)
        val limitMin = cfg.optInt("volume_guard_minutes", 60)
        synchronized(vgLock) {
            vgExposureSecs = (limitMin * 60).toDouble()
            vgAlerted = true
        }
        JblNotifications.sendVolumeGuardAlert(context, thresh, limitMin)
        val st = getVolumeGuardState()
        emitEvent("volume_guard", JSONObject().put("volume_guard", st))
        emitEvent("volume_guard_alert", JSONObject().put("volume_guard", st))
        return JSONObject().put("ok", true).put("volume_guard", st)
    }

    private fun startVolumeGuardLoop() {
        vgJob = scope.launch {
            var lastMs = SystemClock.elapsedRealtime()
            while (isActive) {
                delay(5000L)
                val now = SystemClock.elapsedRealtime()
                val dt = ((now - lastMs) / 1000.0).coerceIn(0.0, 15.0)
                lastMs = now

                val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
                val cur = am?.getStreamVolume(AudioManager.STREAM_MUSIC) ?: 0
                val maxV = (am?.getStreamMaxVolume(AudioManager.STREAM_MUSIC) ?: 15).coerceAtLeast(1)
                val pct = (cur * 100) / maxV
                val playing = am?.isMusicActive == true
                val pinging = pingActive.get()

                val cfg = readConfigObject()
                val enabled = cfg.optBoolean("volume_guard_enabled", true)
                val thresh = cfg.optInt("volume_guard_threshold", 75)
                val limitMin = cfg.optInt("volume_guard_minutes", 60)
                val limitSecs = (limitMin * 60).toDouble()

                var changed = false
                var shouldNudge = false
                synchronized(vgLock) {
                    if (vgVolPct != pct || vgPlaying != playing) changed = true
                    vgVolPct = pct
                    vgPlaying = playing
                    if (enabled && !pinging && playing && pct > thresh) {
                        vgCoolSecs = 0.0
                        vgExposureSecs += dt
                        if (now - vgLastEmitMs >= 15000L) changed = true
                        if (vgExposureSecs >= limitSecs && !vgAlerted) {
                            vgAlerted = true
                            shouldNudge = true
                        }
                    } else if (vgExposureSecs > 0.0) {
                        vgCoolSecs += dt
                        if (vgCoolSecs >= 120.0) {
                            vgExposureSecs = 0.0
                            vgAlerted = false
                            changed = true
                        }
                    }
                }
                if (shouldNudge) {
                    vgLastEmitMs = now
                    JblNotifications.sendVolumeGuardAlert(context, thresh, limitMin)
                    val st = getVolumeGuardState()
                    emitEvent("volume_guard", JSONObject().put("volume_guard", st))
                    emitEvent("volume_guard_alert", JSONObject().put("volume_guard", st))
                } else if (changed) {
                    vgLastEmitMs = now
                    emitEvent("volume_guard", JSONObject().put("volume_guard", getVolumeGuardState()))
                }
            }
        }
    }

    private fun buildAudioStatus(): JSONObject {
        val bands = JSONArray()
        val wave = JSONArray()
        for (i in 0 until 12) bands.put(0)
        for (i in 0 until 32) wave.put(0)
        return JSONObject()
            .put("ok", true)
            .put("available", false)
            .put("active", false)
            .put("source", "android")
            .put("level", 0.0)
            .put("db", -96.0)
            .put("bands", bands)
            .put("wave", wave)
    }

    private fun startStartupUpdateCheck() {
        scope.launch {
            delay(2200L)
            if (readConfigObject().optBoolean("auto_update", true)) {
                checkAppUpdate(notifyIfAvailable = true)
            }
        }
    }

    private fun getAppUpdateState(): JSONObject {
        val cfg = readConfigObject()
        return synchronized(updateLock) {
            JSONObject(updateState.toString())
                .put("autoUpdate", cfg.optBoolean("auto_update", true))
                .put("currentVersion", BuildConfig.VERSION_NAME)
        }
    }

    private fun setAppUpdateState(patch: (JSONObject) -> Unit, emit: Boolean = true): JSONObject {
        val snap = synchronized(updateLock) {
            patch(updateState)
            updateState.put("autoUpdate", readConfigObject().optBoolean("auto_update", true))
            JSONObject(updateState.toString())
        }
        if (emit) emitEvent("app_update", snap)
        return snap
    }

    private fun openFollowedHttp(urlStr: String, accept: String? = null, timeoutMs: Int = 8000): HttpURLConnection {
        var cur = urlStr
        for (hop in 0 until 8) {
            val conn = (URL(cur).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                instanceFollowRedirects = false
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
                if (accept != null) setRequestProperty("Accept", accept)
                setRequestProperty("User-Agent", "jbl-tune-770nc-android/${BuildConfig.VERSION_NAME}")
            }
            val code = conn.responseCode
            if (code in listOf(301, 302, 303, 307, 308)) {
                val loc = conn.getHeaderField("Location")
                conn.disconnect()
                if (loc.isNullOrBlank()) throw RuntimeException("Redirect without Location")
                cur = URL(URL(cur), loc).toString()
                continue
            }
            return conn
        }
        throw RuntimeException("Too many redirects")
    }

    private fun checkAppUpdate(notifyIfAvailable: Boolean = false): JSONObject {
        val activeStatus = synchronized(updateLock) { updateState.optString("status", "idle") }
        if (activeStatus == "downloading") return getAppUpdateState()
        setAppUpdateState({
            it.put("ok", true).put("status", "checking").put("error", JSONObject.NULL)
        }, emit = !notifyIfAvailable)

        return try {
            val conn = openFollowedHttp(
                "https://api.github.com/repos/Wayn-Git/JBL-Headphones-Linux/releases/latest",
                accept = "application/vnd.github+json",
                timeoutMs = 7000
            )
            val code = conn.responseCode
            val txt = (if (code in 200..299) conn.inputStream else conn.errorStream)?.bufferedReader()?.readText().orEmpty()
            conn.disconnect()
            if (code !in 200..299) throw RuntimeException("HTTP $code")
            val rel = JSONObject(txt)
            val tag = rel.optString("tag_name", "")
            val ver = tag.removePrefix("v")
            val newer = ver.isNotBlank() && compareSemver(ver, BuildConfig.VERSION_NAME) > 0
            val assets = rel.optJSONArray("assets") ?: JSONArray()
            var apkUrl: String? = null
            for (i in 0 until assets.length()) {
                val a = assets.optJSONObject(i) ?: continue
                val name = a.optString("name", "")
                if (name.endsWith(".apk", ignoreCase = true)) {
                    apkUrl = a.optString("browser_download_url", "").ifBlank { null }
                    break
                }
            }
            val existingReady = downloadedApkPath?.let { p ->
                val f = File(p)
                f.isFile && f.name.contains("-$ver.") && isValidApkFile(f)
            } == true
            val nextStatus = when {
                !newer -> "up-to-date"
                existingReady -> "ready"
                else -> "available"
            }
            val snap = setAppUpdateState({
                it.put("ok", true)
                    .put("status", nextStatus)
                    .put("availableVersion", if (ver.isNotBlank()) ver else JSONObject.NULL)
                    .put("availableTag", if (tag.isNotBlank()) tag else JSONObject.NULL)
                    .put("releaseNotes", rel.optString("body", ""))
                    .put("releaseUrl", rel.optString("html_url", "https://github.com/Wayn-Git/JBL-Headphones-Linux/releases"))
                    .put("downloadUrl", apkUrl ?: JSONObject.NULL)
                    .put("canSelfUpdate", apkUrl != null)
                    .put("appliedOnDisk", existingReady)
                    .put("progress", if (existingReady) 100 else 0)
                    .put("checkedAt", Instant.now().toString())
                    .put("error", JSONObject.NULL)
            }, emit = true)
            if (newer && notifyIfAvailable) {
                JblNotifications.sendAppUpdateAvailable(context, ver)
            }
            snap
        } catch (e: Exception) {
            setAppUpdateState({
                it.put("ok", false)
                    .put("status", "error")
                    .put("error", e.message ?: "Update check failed")
                    .put("checkedAt", Instant.now().toString())
            }, emit = !notifyIfAvailable)
        }
    }

    private fun isValidApkFile(file: File): Boolean {
        if (!file.isFile || file.length() < 1024L) return false
        return try {
            file.inputStream().use { inp ->
                val hdr = ByteArray(4)
                inp.read(hdr) == 4 && hdr[0] == 0x50.toByte() && hdr[1] == 0x4B.toByte() && hdr[2] == 0x03.toByte() && hdr[3] == 0x04.toByte()
            }
        } catch (_: Exception) {
            false
        }
    }

    private fun startInAppUpdate(): JSONObject {
        val cur = getAppUpdateState()
        val existing = downloadedApkPath?.let { File(it) }
        if (cur.optString("status") == "ready" && existing != null && isValidApkFile(existing)) {
            return launchApkInstaller(existing)
        }
        if (cur.optString("status") == "downloading") {
            return cur
        }
        val ver = cur.optString("availableVersion", "").ifBlank { "latest" }
        val dlUrl = cur.optString("downloadUrl", "").ifBlank { null }
            ?: return setAppUpdateState({
                it.put("ok", false).put("status", "error").put("error", "No APK download URL available.")
            })

        val initial = setAppUpdateState({
            it.put("ok", true).put("status", "downloading").put("progress", 0).put("error", JSONObject.NULL)
        })

        updateJob?.cancel()
        updateJob = scope.launch {
            val updDir = File(context.cacheDir, "updates").apply { mkdirs() }
            val safeVer = ver.replace(Regex("[^0-9A-Za-z._-]"), "_")
            val tmpFile = File(updDir, "JBL-Tune-770NC-$safeVer.apk.part")
            val finalFile = File(updDir, "JBL-Tune-770NC-$safeVer.apk")
            try {
                val conn = openFollowedHttp(dlUrl, timeoutMs = 20000)
                val code = conn.responseCode
                if (code !in 200..299) {
                    conn.disconnect()
                    throw RuntimeException("Download failed (HTTP $code)")
                }
                val total = conn.contentLengthLong
                var downloaded = 0L
                var lastPct = -1
                conn.inputStream.use { inp ->
                    FileOutputStream(tmpFile).use { out ->
                        val buf = ByteArray(32768)
                        while (isActive) {
                            val n = inp.read(buf)
                            if (n <= 0) break
                            out.write(buf, 0, n)
                            downloaded += n
                            val pct = if (total > 0L) ((downloaded * 100L) / total).toInt().coerceIn(0, 99) else 0
                            if (pct >= lastPct + 4 || (lastPct < 0 && pct >= 0)) {
                                lastPct = pct
                                setAppUpdateState({ it.put("status", "downloading").put("progress", pct) })
                            }
                        }
                    }
                }
                conn.disconnect()
                if (!isValidApkFile(tmpFile)) {
                    tmpFile.delete()
                    throw RuntimeException("Downloaded file is not a valid APK.")
                }
                if (finalFile.exists()) finalFile.delete()
                if (!tmpFile.renameTo(finalFile)) {
                    tmpFile.copyTo(finalFile, overwrite = true)
                    tmpFile.delete()
                }
                downloadedApkPath = finalFile.absolutePath
                setAppUpdateState({
                    it.put("ok", true)
                        .put("status", "ready")
                        .put("progress", 100)
                        .put("appliedOnDisk", true)
                        .put("error", JSONObject.NULL)
                })
                launchApkInstaller(finalFile)
            } catch (e: Exception) {
                tmpFile.delete()
                setAppUpdateState({
                    it.put("ok", false)
                        .put("status", "error")
                        .put("progress", 0)
                        .put("error", e.message ?: "APK download failed")
                })
            }
        }
        return initial
    }

    private fun launchApkInstaller(apkFile: File): JSONObject {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            val permIntent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            try {
                context.startActivity(permIntent)
            } catch (_: Exception) {}
            return setAppUpdateState({
                it.put("ok", true)
                    .put("status", "ready")
                    .put("progress", 100)
                    .put("error", "Allow 'Install unknown apps' in Settings, then tap Install update.")
            })
        }
        return try {
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apkFile)
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(installIntent)
            setAppUpdateState({
                it.put("ok", true).put("status", "ready").put("progress", 100).put("error", JSONObject.NULL)
            })
        } catch (e: Exception) {
            setAppUpdateState({
                it.put("ok", false).put("status", "error").put("error", "Could not launch installer: ${e.message}")
            })
        }
    }

    private fun compareSemver(a: String, b: String): Int {
        val pa = a.substringBefore("-").split(".").map { it.toIntOrNull() ?: 0 }
        val pb = b.substringBefore("-").split(".").map { it.toIntOrNull() ?: 0 }
        for (i in 0 until 3) {
            val va = pa.getOrElse(i) { 0 }
            val vb = pb.getOrElse(i) { 0 }
            if (va != vb) return va.compareTo(vb)
        }
        return 0
    }

    private fun pcBridgeUrl(): String? = readConfigObject().optString("pc_bridge_url", "").trim().ifBlank { null }

    private fun postLanBridge(endpoint: String, payload: JSONObject = JSONObject()): Boolean {
        val base = pcBridgeUrl()?.trimEnd('/') ?: return false
        return try {
            val conn = (URL("$base$endpoint").openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 2500
                readTimeout = 2500
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
            }
            conn.outputStream.use { it.write(payload.toString().toByteArray()) }
            val ok = conn.responseCode in 200..299
            conn.disconnect()
            ok
        } catch (_: Exception) {
            false
        }
    }

    private fun handoffToPc(body: JSONObject = JSONObject()): JSONObject {
        pauseAndroidMedia()
        race.release()
        manualHandoffPc = true
        syncKeepAwakeState()
        activeHostId = body.optString("host_id", "pc").ifBlank { "pc" }
        activeHostName = body.optString("name", "").ifBlank { pcBridgeUrl()?.let { "PC ($it)" } ?: "PC" }
        activeHostKind = body.optString("kind", "pc").ifBlank { "pc" }
        val remoteOk = postLanBridge("/api/handoff/to-pc", JSONObject().put("address", selectedMac ?: JSONObject.NULL))
        val payload = getBluetoothDevices()
        emitEvent("audio_host", JSONObject()
            .put("active_host_id", activeHostId)
            .put("active_host_name", activeHostName)
            .put("active_host_kind", activeHostKind)
            .put("hosts", payload.optJSONArray("hosts"))
        )
        return payload
            .put("target", "pc")
            .put("pc_notified", remoteOk)
    }

    private fun handoffToPhone(body: JSONObject): JSONObject {
        manualHandoffPc = false
        syncKeepAwakeState()
        activeHostId = body.optString("host_id", "phone").ifBlank { "phone" }
        activeHostName = body.optString("name", localPhoneName()).ifBlank { localPhoneName() }
        activeHostKind = body.optString("kind", "phone").ifBlank { "phone" }
        val remoteOk = postLanBridge("/api/handoff/to-phone", JSONObject().put("address", selectedMac ?: JSONObject.NULL))
        val payload = getBluetoothDevices()
        emitEvent("audio_host", JSONObject()
            .put("active_host_id", activeHostId)
            .put("active_host_name", activeHostName)
            .put("active_host_kind", activeHostKind)
            .put("hosts", payload.optJSONArray("hosts"))
        )
        return payload
            .put("target", "phone")
            .put("pc_notified", remoteOk)
    }

    private fun addHost(body: JSONObject): JSONObject {
        val rawName = body.optString("name", "").trim().take(48)
        if (rawName.isEmpty()) throw IllegalArgumentException("Device name cannot be empty.")
        val kind = body.optString("kind", "phone").trim().lowercase().let {
            if (it in listOf("phone", "tablet", "laptop", "pc")) it else "phone"
        }
        val url = body.optString("url", "").trim().ifBlank {
            if (rawName.startsWith("http://") || rawName.startsWith("https://")) rawName else ""
        }
        val cfg = readConfigObject()
        val list = cfg.optJSONArray("multipoint_devices") ?: JSONArray()
        val slug = rawName.lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-').ifEmpty { "device" }
        val newId = "custom:$slug-${System.currentTimeMillis() % 100000L}"
        list.put(JSONObject().put("id", newId).put("name", rawName).put("kind", kind))
        cfg.put("multipoint_devices", list)
        if (url.isNotEmpty()) cfg.put("pc_bridge_url", url)
        prefs.edit().putString("config_json", cfg.toString()).apply()
        val payload = getBluetoothDevices()
        emitEvent("audio_host", JSONObject()
            .put("active_host_id", activeHostId)
            .put("active_host_name", activeHostName)
            .put("active_host_kind", activeHostKind)
            .put("hosts", payload.optJSONArray("hosts"))
        )
        return payload
    }

    private fun removeHost(body: JSONObject): JSONObject {
        val target = body.optString("id", body.optString("host_id", body.optString("name", ""))).trim()
        val cfg = readConfigObject()
        val list = cfg.optJSONArray("multipoint_devices") ?: JSONArray()
        val next = JSONArray()
        for (i in 0 until list.length()) {
            val item = list.optJSONObject(i) ?: continue
            if (item.optString("id") != target && item.optString("name") != target) {
                next.put(item)
            }
        }
        cfg.put("multipoint_devices", next)
        if (activeHostId == target) {
            manualHandoffPc = false
            activeHostId = "phone"
            activeHostName = localPhoneName()
            activeHostKind = "phone"
        }
        prefs.edit().putString("config_json", cfg.toString()).apply()
        val payload = getBluetoothDevices()
        emitEvent("audio_host", JSONObject()
            .put("active_host_id", activeHostId)
            .put("active_host_name", activeHostName)
            .put("active_host_kind", activeHostKind)
            .put("hosts", payload.optJSONArray("hosts"))
        )
        return payload
    }

    private fun handleAncTransition(nextMode: String?, source: String, initializeOnly: Boolean) {
        if (nextMode !in listOf("on", "off", "ambient", "talkthru")) return
        val prev = lastAncMode
        lastAncMode = nextMode
        if (initializeOnly || prev == nextMode) return
        val cfg = readConfigObject()
        if (!cfg.optBoolean("auto_pause_talkthru", true)) return
        if (nextMode == "talkthru" && prev != "talkthru") {
            if (pauseAndroidMedia()) {
                pausedByTalkThru = true
                emitEvent("talkthru_media", JSONObject()
                    .put("action", "paused")
                    .put("players", JSONArray().put("Android Media"))
                    .put("source", source)
                )
            }
        } else if (prev == "talkthru" && nextMode != "talkthru" && pausedByTalkThru) {
            pausedByTalkThru = false
            resumeAndroidMedia()
            emitEvent("talkthru_media", JSONObject()
                .put("action", "resumed")
                .put("players", JSONArray().put("Android Media"))
                .put("source", source)
            )
        }
    }

    private fun handleRacePush(ev: Map<String, Any?>) {
        when (ev["type"] as? String) {
            "anc" -> {
                val anc = ev["anc"] as? String ?: return
                synchronized(stateLock) { liveState["anc"] = anc }
                JblNotifications.updateStatus(context, null, anc)
                emitEvent("anc", JSONObject()
                    .put("anc", anc)
                    .put("mode", ev["mode"] ?: anc)
                    .put("code", ev["code"] ?: 0)
                )
                handleAncTransition(anc, source = "earcup", initializeOnly = false)
            }
            "battery" -> {
                val pct = ev["battery"] as? Int ?: return
                synchronized(stateLock) { liveState["battery"] = pct }
                JblNotifications.updateStatus(context, pct, null)
                emitEvent("battery", JSONObject().put("battery", pct))
            }
            "eq" -> {
                if (eqWriting) return
                val idx = ev["index"] as? Int ?: return
                @Suppress("UNCHECKED_CAST")
                val bands = ev["bands"] as? List<EqBand>
                val eqObj = JSONObject()
                    .put("enabled", idx != 0)
                    .put("index", idx)
                (ev["preset"] as? String)?.let { eqObj.put("preset", it) }
                if (bands != null) {
                    eqObj.put("bands", bandsToJson(bands))
                    eqObj.put("has_data", bands.isNotEmpty())
                }
                emitEvent("eq", JSONObject().put("eq", eqObj))
            }
            "voiceaware" -> {
                val cur: MutableMap<String, Any?> = synchronized(stateLock) {
                    @Suppress("UNCHECKED_CAST")
                    (liveState["voiceaware"] as? Map<String, Any?>)?.toMutableMap()
                } ?: mutableMapOf("enabled" to false, "level" to "low")
                (ev["enabled"] as? Boolean)?.let { cur["enabled"] = it }
                (ev["level"] as? String)?.let { cur["level"] = it }
                synchronized(stateLock) { liveState["voiceaware"] = cur }
                emitEvent("voiceaware", JSONObject().put("voiceaware", JSONObject(cur as Map<*, *>)))
            }
        }
    }

    private fun handleTransportDisconnect(reason: String) {
        synchronized(stateLock) { liveState["connected"] = false }
        syncKeepAwakeState(connectedOverride = false)
        emitEvent("connection", JSONObject().put("connected", false).put("error", reason))
    }

    private fun buildEventSnapshot(): JSONObject {
        val snap = JSONObject()
        synchronized(stateLock) {
            for ((k, v) in liveState) {
                snap.put(k, v ?: JSONObject.NULL)
            }
        }
        snap.put("event", "snapshot")
        snap.put("sleep_timer", getSleepTimerState())
        snap.put("find_ping", getFindPingState())
        snap.put("volume_guard", getVolumeGuardState())
        snap.put("bluez_watchdog", false)
        snap.put("keep_awake_connected", readConfigObject().optBoolean("keep_awake_connected", true))
        snap.put("active_audio_host", currentHostSummary())
        snap.put("demo", false)
        if (!snap.has("connected")) snap.put("connected", race.isConnected())
        if (!snap.has("address")) snap.put("address", selectedMac ?: JSONObject.NULL)
        return snap
    }

    private fun emitEvent(eventName: String, payload: JSONObject) {
        val copy = JSONObject(payload.toString())
        copy.put("event", eventName)
        copy.put("ts", System.currentTimeMillis() / 1000.0)
        pushNamedEvent(eventName, copy.toString())
    }

    private fun bandsToJson(bands: List<EqBand>): JSONArray = JSONArray().apply {
        for (b in bands) {
            put(
                JSONObject()
                    .put("enable", b.enable)
                    .put("type", b.type)
                    .put("freq", b.freq)
                    .put("gain", b.gain)
                    .put("q", b.q)
                    .put("bw", b.bw)
            )
        }
    }

    private fun errJson(msg: String, code: String): String =
        JSONObject().put("ok", false).put("error", msg).put("error_code", code).toString()
}
