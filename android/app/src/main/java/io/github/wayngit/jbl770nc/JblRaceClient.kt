package io.github.wayngit.jbl770nc

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothSocket
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.roundToInt

data class RaceFrame(val kind: Int, val opcode: Int, val payload: ByteArray)

data class PeqLayout(
    val isV3: Boolean,
    val audioPath: Int,
    val subsetBase: Int,
    val coefCustomBase: Int,
    var rtLead: Int
)

data class PeqNvKeys(
    val isV3: Boolean,
    val nvOffset: Int,
    val audioPath: Int,
    val subsetBase: Int,
    val ui: Int,
    val ext: Int,
    val peak: Int,
    val coef: Int,
    val rtLead: Int
)

class BluetoothBridgeException(
    val errorCode: String,
    message: String,
    val deviceMac: String? = null,
    val deviceName: String? = null
) : RuntimeException(message)

/**
 * Android Bluetooth Classic SPP / Airoha RACE client for JBL Tune 770NC.
 * Maintains a persistent RX reader while foregrounded for live physical button events
 * (0x5C/0x5D) and releases RFCOMM cleanly when backgrounded.
 */
class JblRaceClient(
    private val adapter: BluetoothAdapter?,
    private val onPushEvent: (Map<String, Any?>) -> Unit = {},
    private val onDisconnect: (String) -> Unit = {}
) {
    companion object {
        val AIROHA_SPP_UUID: UUID = UUID.fromString("00000000-0000-0000-0099-aabbccddeeff")

        const val REQUEST = 0x5A
        const val RESPONSE = 0x5B
        const val NOTIFY = 0x5C
        const val INDICATION = 0x5D

        // Verified RACE opcodes
        const val OP_DEVICE_COLOR = 0x000E
        const val OP_GET_SAFE_SOUND = 0x0014
        const val OP_SET_SAFE_SOUND = 0x0015
        const val OP_SET_LR_BALANCE = 0x0036
        const val OP_GET_LR_BALANCE = 0x0037
        const val OP_WRITE_HM_CMD = 0x0093
        const val OP_SET_CONFIG = 0x0900
        const val OP_GET_CONFIG = 0x0901
        const val OP_HOSTAUDIO_PEQ_SAVE_STATUS = 0x09FD
        const val OP_NVKEY_READ = 0x0A00
        const val OP_NVKEY_WRITE = 0x0A01
        const val OP_GET_SERIAL = 0x0A0C
        const val OP_GET_BATTERY = 0x0CD6
        const val OP_DSP_REALTIME_PEQ = 0x0E03
        const val OP_SET_ANC = 0x0E06
        const val OP_SMART_SWITCH = 0x1101
        const val OP_MMI_KEY_EVENT = 0x1101
        const val OP_SET_COMMON_CFG = 0x2C82
        const val OP_GET_COMMON_CFG = 0x2C83
        const val OP_FIND_ME = 0x2C01

        // 0x0900 / 0x0901 modules
        const val MOD_PEQ_GROUP = 0x0000
        const val MOD_VP_ONOFF = 0x0001
        const val MOD_ANC_MODE = 0x0005
        const val MOD_AMBIENT_LEVEL = 0x0007

        // Airoha Notify module IDs
        const val NOTIFY_ANC_STATUS = 5
        const val NOTIFY_EQ_UI_PARAM = 28
        const val NOTIFY_AGENT_BATTERY = 101
        const val NOTIFY_VOICE_AWARE_LEVEL = 206
        const val NOTIFY_VOICE_AWARE_STATUS = 207
        const val NOTIFY_SIDE_TONE_LEVEL = 208

        // 0x2C82 / 0x2C83 common config types
        const val CFG_AUTO_POWER_OFF = 0x0001
        const val CFG_SIDETONE_LEVEL = 0x0006
        const val CFG_SIDETONE_ONOFF = 0x0007
        const val CFG_VP_LANG_INDEX = 0x0009

        const val KEY_POWER_OFF = 0x0018
        const val NVKEY_VA_INDEX = 0xF2EA
        const val NVKEY_SERIAL = 0xF303

        const val NVKEY_PEQ_AUDIO_PATH = 0xF233
        const val NVKEY_PEQ_SUBSET_BASE = 0xF234
        const val NVKEY_PEQ_COEF_CUSTOM_BASE = 0xF27C

        const val NVKEY_PEQ_V3_AUDIO_PATH = 0xE401
        const val NVKEY_PEQ_V3_SUBSET_BASE = 0xE402
        const val NVKEY_PEQ_V3_COEF_CUSTOM_BASE = 0xE42C

        const val NVKEY_PEQ_UI_BASE = 0xEF00
        const val NVKEY_PEQ_UI_EXT_BASE = 0xEF10
        const val NVKEY_PEQ_UI_PEAK_BASE = 0xEF20

        const val HM_FEATURE_LE_AUDIO = 0x01
        const val BALANCE_CENTER = 100
        const val BALANCE_MIN = 90
        const val BALANCE_MAX = 110

        val ANC_MODES = mapOf(
            0x00 to "off",
            0x01 to "on (noise cancelling)",
            0x09 to "talkthru",
            0x0A to "ambient",
            0x0B to "talkthru"
        )

        val ANC_CODE_TO_KEY = mapOf(
            0x00 to "off",
            0x01 to "on",
            0x02 to "on",
            0x03 to "on",
            0x04 to "on",
            0x09 to "talkthru",
            0x0A to "ambient",
            0x0B to "talkthru"
        )

        val ANC_WRITES = mapOf(
            "on" to byteArrayOf(0x00, 0x0A, 0x01),
            "off" to byteArrayOf(0x00, 0x0B),
            "ambient" to byteArrayOf(0x00, 0x0A, 0x0A),
            "talkthru" to byteArrayOf(0x00, 0x0A, 0x0B)
        )

        val ANC_EXPECTED = mapOf(
            "on" to setOf(0x01),
            "off" to setOf(0x00),
            "ambient" to setOf(0x0A),
            "talkthru" to setOf(0x0B, 0x09)
        )

        val VOICEAWARE_LEVELS = mapOf("low" to 1, "mid" to 2, "high" to 3)
        val VOICEAWARE_NAMES = mapOf(1 to "low", 2 to "mid", 3 to "high")

        val SMART_AV_PRESETS = mapOf(
            "audio" to intArrayOf(256, 53, 150, 250),
            "video" to intArrayOf(197, 46, 100, 250)
        )

        val AI_MODES = mapOf("alexa" to 0, "google" to 1, "xiaowei" to 2, "xiaoai" to 3, "native" to 0xFF)
        val AI_NAMES = AI_MODES.entries.associate { (k, v) -> v to k }

        fun u16le(v: Int): ByteArray = byteArrayOf((v and 0xFF).toByte(), ((v ushr 8) and 0xFF).toByte())

        fun buildFrame(opcode: Int, payload: ByteArray = ByteArray(0), kind: Int = REQUEST): ByteArray {
            val buf = ByteBuffer.allocate(6 + payload.size).order(ByteOrder.LITTLE_ENDIAN)
            buf.put(0x05)
            buf.put(kind.toByte())
            buf.putShort((2 + payload.size).toShort())
            buf.putShort(opcode.toShort())
            buf.put(payload)
            return buf.array()
        }
    }

    private val connLock = Any()
    private val reqLock = Any()
    private var socket: BluetoothSocket? = null
    private var inStream: InputStream? = null
    private var outStream: OutputStream? = null
    @Volatile private var connectedMac: String? = null
    private val readerRunning = AtomicBoolean(false)
    private var readerThread: Thread? = null

    @Volatile private var peqLayout: PeqLayout? = null
    private val ensuredSubsetCoefs = HashSet<Int>()
    @Volatile private var activeEqSlot: Int? = null

    private data class Waiter(
        val wantKind: Int?,
        val wantOpcode: Int,
        val matcher: (ByteArray) -> Boolean,
        val latch: CountDownLatch = CountDownLatch(1),
        @Volatile var result: ByteArray? = null,
        @Volatile var error: String? = null
    )

    private val waiters = CopyOnWriteArrayList<Waiter>()

    fun isConnected(mac: String? = null): Boolean {
        val s = socket ?: return false
        if (!s.isConnected || !readerRunning.get()) return false
        return mac == null || connectedMac.equals(mac, ignoreCase = true)
    }

    private fun checkAclConnected(dev: BluetoothDevice): Boolean? {
        return try {
            val m = BluetoothDevice::class.java.getMethod("isConnected")
            m.invoke(dev) as? Boolean
        } catch (_: Exception) {
            null
        }
    }

    @SuppressLint("MissingPermission")
    fun findJblAddress(preferred: String? = null): String? {
        val bt = adapter ?: return null
        if (!bt.isEnabled) {
            throw BluetoothBridgeException("bt_error", "Bluetooth is turned off on this phone.")
        }
        val bonded = try {
            bt.bondedDevices ?: emptySet()
        } catch (se: SecurityException) {
            throw BluetoothBridgeException("bt_error", "Bluetooth permission is required to list paired headsets.")
        }
        fun safeName(dev: BluetoothDevice): String = try { dev.name ?: "" } catch (_: SecurityException) { "" }
        val jblBonded = bonded.filter { dev ->
            val name = safeName(dev)
            name.contains("Tune 770", ignoreCase = true) ||
                name.contains("770NC", ignoreCase = true) ||
                name.contains("JBL", ignoreCase = true)
        }
        if (!preferred.isNullOrBlank()) {
            val match = bonded.firstOrNull { it.address.equals(preferred, ignoreCase = true) }
            if (match != null && checkAclConnected(match) == true) return match.address
        }
        val connected770 = jblBonded.firstOrNull {
            safeName(it).contains("770", ignoreCase = true) && checkAclConnected(it) == true
        }
        if (connected770 != null) return connected770.address
        val connectedJbl = jblBonded.firstOrNull { checkAclConnected(it) == true }
        if (connectedJbl != null) return connectedJbl.address
        if (!preferred.isNullOrBlank()) {
            val match = bonded.firstOrNull { it.address.equals(preferred, ignoreCase = true) }
            if (match != null) return match.address
        }
        return jblBonded.firstOrNull { safeName(it).contains("770", ignoreCase = true) }?.address
            ?: jblBonded.firstOrNull()?.address
    }

    @SuppressLint("MissingPermission")
    fun ensureConnected(mac: String) {
        synchronized(connLock) {
            val existing = socket
            if (existing != null && existing.isConnected && readerRunning.get() && connectedMac.equals(mac, ignoreCase = true)) {
                return
            }
            closeInternal()
            val bt = adapter ?: throw BluetoothBridgeException("bt_error", "Bluetooth adapter unavailable.")
            if (!bt.isEnabled) {
                throw BluetoothBridgeException("bt_error", "Bluetooth is turned off on this phone.")
            }
            val dev = try {
                bt.getRemoteDevice(mac.uppercase())
            } catch (iae: IllegalArgumentException) {
                throw BluetoothBridgeException("not_found", "Invalid Bluetooth MAC address: $mac")
            }
            val devName = try { dev.name } catch (_: SecurityException) { null } ?: "JBL Tune 770NC"
            val aclState = checkAclConnected(dev)
            val aclConnected = aclState == true
            if (aclState == false) {
                throw BluetoothBridgeException(
                    "not_connected",
                    "Turn on your headphones and connect via Bluetooth.",
                    deviceMac = mac.uppercase(),
                    deviceName = devName
                )
            }
            try {
                if (bt.isDiscovering) bt.cancelDiscovery()
            } catch (_: SecurityException) {}

            var lastErr: Exception? = null
            for (attempt in 0..2) {
                var candidate: BluetoothSocket? = null
                try {
                    candidate = when (attempt) {
                        0 -> dev.createInsecureRfcommSocketToServiceRecord(AIROHA_SPP_UUID)
                        1 -> dev.createRfcommSocketToServiceRecord(AIROHA_SPP_UUID)
                        else -> {
                            // Direct RFCOMM channel 21 fallback for OEM stacks whose UUID SDP lookup lags
                            val m = android.bluetooth.BluetoothDevice::class.java.getMethod("createInsecureRfcommSocket", Int::class.javaPrimitiveType)
                            m.invoke(dev, 21) as BluetoothSocket
                        }
                    }
                    candidate.connect()
                    socket = candidate
                    inStream = candidate.inputStream
                    outStream = candidate.outputStream
                    connectedMac = mac.uppercase()
                    startReader(candidate.inputStream, mac.uppercase())
                    android.util.Log.i("JblRace", "RFCOMM channel 21 connected to $mac (attempt=$attempt)")
                    return
                } catch (se: SecurityException) {
                    try { candidate?.close() } catch (_: Exception) {}
                    throw BluetoothBridgeException("bt_error", "Bluetooth Connect permission not granted.")
                } catch (e: Exception) {
                    val cause = (e as? java.lang.reflect.InvocationTargetException)?.targetException ?: e
                    if (cause !is IOException && e !is ReflectiveOperationException) throw cause
                    lastErr = cause as? Exception ?: e
                    android.util.Log.w("JblRace", "RFCOMM connect attempt $attempt failed for $mac (acl=$aclConnected): ${lastErr.message}")
                    try { candidate?.close() } catch (_: Exception) {}
                    if (attempt < 2) {
                        try { Thread.sleep(150L) } catch (_: InterruptedException) {}
                    }
                }
            }
            if (aclConnected) {
                throw BluetoothBridgeException(
                    "busy",
                    "Connected to another device. Close the JBL app on your other device or PC, then retry.",
                    deviceMac = mac.uppercase(),
                    deviceName = devName
                )
            }
            throw BluetoothBridgeException(
                "not_connected",
                "Turn on your headphones and connect via Bluetooth.",
                deviceMac = mac.uppercase(),
                deviceName = devName
            )
        }
    }

    fun release() {
        synchronized(connLock) { closeInternal() }
    }

    private fun closeInternal() {
        readerRunning.set(false)
        for (w in waiters) {
            w.error = "Transport closed"
            w.latch.countDown()
        }
        waiters.clear()
        try { inStream?.close() } catch (_: Exception) {}
        try { outStream?.close() } catch (_: Exception) {}
        try { socket?.close() } catch (_: Exception) {}
        socket = null
        inStream = null
        outStream = null
        connectedMac = null
        readerThread = null
        peqLayout = null
        ensuredSubsetCoefs.clear()
        activeEqSlot = null
    }

    private fun startReader(input: InputStream, mac: String) {
        readerRunning.set(true)
        val t = Thread({
            val buf = ByteArrayOutputStream()
            val chunk = ByteArray(4096)
            var unexpectedErr: String? = null
            try {
                while (readerRunning.get()) {
                    val n = try {
                        input.read(chunk)
                    } catch (e: IOException) {
                        if (readerRunning.get()) unexpectedErr = e.message ?: "disconnected"
                        -1
                    }
                    if (n <= 0) {
                        if (readerRunning.get() && unexpectedErr == null) {
                            unexpectedErr = "The headset closed the connection."
                        }
                        break
                    }
                    buf.write(chunk, 0, n)
                    val raw = buf.toByteArray()
                    var pos = 0
                    while (pos < raw.size) {
                        if ((raw[pos].toInt() and 0xFF) != 0x05) {
                            pos++
                            continue
                        }
                        if (raw.size - pos < 6) break
                        val kind = raw[pos + 1].toInt() and 0xFF
                        val length = (raw[pos + 2].toInt() and 0xFF) or ((raw[pos + 3].toInt() and 0xFF) shl 8)
                        val opcode = (raw[pos + 4].toInt() and 0xFF) or ((raw[pos + 5].toInt() and 0xFF) shl 8)
                        if (kind !in listOf(REQUEST, RESPONSE, NOTIFY, INDICATION) || length < 2) {
                            pos++
                            continue
                        }
                        if (raw.size - pos < 4 + length) break
                        val payload = raw.copyOfRange(pos + 6, pos + 4 + length)
                        pos += 4 + length
                        dispatchFrame(RaceFrame(kind, opcode, payload))
                    }
                    buf.reset()
                    if (pos < raw.size) buf.write(raw, pos, raw.size - pos)
                }
            } finally {
                val wasExpected = !readerRunning.getAndSet(false)
                if (!wasExpected) {
                    synchronized(connLock) {
                        if (connectedMac == mac) {
                            closeInternal()
                        }
                    }
                    onDisconnect(unexpectedErr ?: "disconnected")
                }
            }
        }, "jbl-race-reader")
        t.isDaemon = true
        t.start()
        readerThread = t
    }

    private fun dispatchFrame(frame: RaceFrame) {
        var matched = false
        for (w in waiters) {
            if ((w.wantKind == null || w.wantKind == frame.kind) &&
                w.wantOpcode == frame.opcode &&
                w.matcher(frame.payload)
            ) {
                w.result = frame.payload
                waiters.remove(w)
                w.latch.countDown()
                matched = true
                break
            }
        }
        if (!matched && (frame.kind == NOTIFY || frame.kind == INDICATION)) {
            parsePush(frame)?.let { onPushEvent(it) }
        }
    }

    private fun parsePush(frame: RaceFrame): Map<String, Any?>? {
        val b = frame.payload
        if (frame.opcode == OP_GET_CONFIG && b.size >= 4 && b[2].toInt() == 0) {
            val mod = (b[0].toInt() and 0xFF) or ((b[1].toInt() and 0xFF) shl 8)
            val valByte = b[3].toInt() and 0xFF
            when (mod) {
                MOD_ANC_MODE -> {
                    return mapOf(
                        "type" to "anc",
                        "code" to valByte,
                        "anc" to (ANC_CODE_TO_KEY[valByte] ?: "on"),
                        "mode" to (ANC_MODES[valByte] ?: "0x%02x".format(valByte))
                    )
                }
                NOTIFY_AGENT_BATTERY -> if (valByte <= 100) {
                    return mapOf("type" to "battery", "battery" to valByte)
                }
                NOTIFY_EQ_UI_PARAM -> {
                    val out = HashMap<String, Any?>()
                    out["type"] = "eq"
                    out["index"] = valByte
                    if (b.size >= 7) {
                        val uiLen = (b[4].toInt() and 0xFF) or ((b[5].toInt() and 0xFF) shl 8)
                        if (6 + uiLen <= b.size) {
                            val bands = PeqDsp.parseUiData(b.copyOfRange(6, 6 + uiLen))?.take(10)
                            if (!bands.isNullOrEmpty()) {
                                out["bands"] = bands
                                out["preset"] = PeqDsp.identifyPreset(bands, valByte)
                            }
                        }
                    }
                    return out
                }
                NOTIFY_VOICE_AWARE_STATUS -> {
                    return mapOf("type" to "voiceaware", "enabled" to (valByte != 0))
                }
                NOTIFY_VOICE_AWARE_LEVEL, NOTIFY_SIDE_TONE_LEVEL -> {
                    return mapOf(
                        "type" to "voiceaware",
                        "level_code" to valByte,
                        "level" to VOICEAWARE_NAMES[valByte]
                    )
                }
            }
        }
        if (frame.opcode == OP_SET_COMMON_CFG) {
            val mod: Int
            val valInt: Int
            if (frame.kind == INDICATION && b.size >= 4 && b[0].toInt() == 0) {
                mod = (b[1].toInt() and 0xFF) or ((b[2].toInt() and 0xFF) shl 8)
                valInt = b[3].toInt() and 0xFF
            } else if (frame.kind == NOTIFY && b.size >= 3) {
                mod = (b[0].toInt() and 0xFF) or ((b[1].toInt() and 0xFF) shl 8)
                valInt = if (mod == CFG_SIDETONE_LEVEL && b.size >= 4) {
                    ByteBuffer.wrap(b, 2, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt()
                } else {
                    b[2].toInt() and 0xFF
                }
            } else {
                return null
            }
            if (mod == CFG_SIDETONE_ONOFF) {
                return mapOf("type" to "voiceaware", "enabled" to (valInt != 0))
            }
            if (mod == CFG_SIDETONE_LEVEL) {
                return mapOf("type" to "voiceaware", "level_code" to valInt, "level" to VOICEAWARE_NAMES[valInt])
            }
        }
        if (frame.opcode == OP_GET_BATTERY && b.size >= 3 && b[0].toInt() == 0) {
            val pct = b[2].toInt() and 0xFF
            if (pct <= 100) return mapOf("type" to "battery", "battery" to pct)
        }
        return null
    }

    fun request(
        mac: String,
        opcode: Int,
        payload: ByteArray = ByteArray(0),
        wantKind: Int? = RESPONSE,
        timeoutMs: Long = 1600L,
        matcher: (ByteArray) -> Boolean = { true }
    ): ByteArray? {
        synchronized(reqLock) {
            var lastErr: Exception? = null
            for (attempt in 0..1) {
                ensureConnected(mac)
                val waiter = Waiter(wantKind, opcode, matcher)
                waiters.add(waiter)
                try {
                    val out = synchronized(connLock) { outStream }
                        ?: throw IOException("RFCOMM stream closed")
                    out.write(buildFrame(opcode, payload))
                    out.flush()
                    waiter.latch.await(timeoutMs, TimeUnit.MILLISECONDS)
                    if (waiter.error != null) {
                        throw IOException(waiter.error)
                    }
                    return waiter.result
                } catch (e: IOException) {
                    lastErr = e
                    release()
                    if (attempt == 0) continue
                } finally {
                    waiters.remove(waiter)
                }
            }
            throw BluetoothBridgeException(
                "not_connected",
                "Bluetooth connection lost with $mac: ${lastErr?.message ?: "closed"}",
                deviceMac = mac.uppercase()
            )
        }
    }

    // --- High-level hardware operations ---

    fun getConfig(mac: String, module: Int): ByteArray? {
        val key = u16le(module)
        return request(mac, OP_GET_CONFIG, key) { b -> b.size >= 3 && b[0] == key[0] && b[1] == key[1] }
    }

    fun getCommon(mac: String, cfgType: Int): ByteArray? {
        val key = u16le(cfgType)
        return request(mac, OP_GET_COMMON_CFG, key) { b -> b.size >= 3 && b[1] == key[0] && b[2] == key[1] }
    }

    fun readNvKey(mac: String, nvKey: Int, maxLen: Int = 1000): ByteArray? {
        val pl = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(nvKey.toShort()).putShort(maxLen.toShort()).array()
        val b = request(mac, OP_NVKEY_READ, pl) ?: return null
        if (b.size < 2) return null
        val len = (b[0].toInt() and 0xFF) or ((b[1].toInt() and 0xFF) shl 8)
        return b.copyOfRange(2, minOf(b.size, 2 + len))
    }

    fun writeNvKey(mac: String, nvKey: Int, data: ByteArray): ByteArray? {
        val pl = ByteArray(2 + data.size)
        val k = u16le(nvKey)
        pl[0] = k[0]; pl[1] = k[1]
        System.arraycopy(data, 0, pl, 2, data.size)
        return request(mac, OP_NVKEY_WRITE, pl, timeoutMs = 2000L)
    }

    data class AncReadResult(val code: Int, val key: String, val mode: String)

    fun getAncMode(mac: String): AncReadResult? {
        val b = getConfig(mac, MOD_ANC_MODE) ?: return null
        if (b.size < 4 || b[2].toInt() != 0) return null
        val code = b[3].toInt() and 0xFF
        val key = ANC_CODE_TO_KEY[code] ?: "on"
        val label = ANC_MODES[code] ?: "unknown (0x%02x)".format(code)
        return AncReadResult(code, key, label)
    }

    data class AncSetResult(val ok: Boolean, val actualMode: String?, val requested: String)

    fun setAncMode(mac: String, mode: String, verify: Boolean = true): AncSetResult {
        val pl = ANC_WRITES[mode] ?: throw IllegalArgumentException("Invalid ANC mode: $mode")
        val reply = request(mac, OP_SET_ANC, pl)
        if (!verify && mode != "talkthru") {
            val ok = reply != null && (reply.isEmpty() || reply[0].toInt() == 0)
            return AncSetResult(ok, null, mode)
        }
        Thread.sleep(if (mode == "talkthru") 180L else 120L)
        var after = getAncMode(mac)
        val expected = ANC_EXPECTED.getValue(mode)
        if (mode == "talkthru" && (after == null || after.code !in expected)) {
            request(mac, OP_SET_ANC, byteArrayOf(0x00, 0x0A, 0x09))
            Thread.sleep(200L)
            after = getAncMode(mac)
        }
        val ok = after != null && after.code in expected
        return AncSetResult(ok, after?.key, mode)
    }

    fun getAmbientLevel(mac: String): Int {
        val b = getConfig(mac, MOD_AMBIENT_LEVEL) ?: return 0
        if (b.size < 5 || b[2].toInt() != 0) return 0
        return ByteBuffer.wrap(b, 3, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt()
    }

    fun setAmbientLevel(mac: String, level: Int) {
        val pl = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN)
            .put(0x00).put(0x1E).putShort(level.toShort()).array()
        request(mac, OP_SET_ANC, pl)
    }

    fun getBattery(mac: String): Int? {
        val b = request(mac, OP_GET_BATTERY, byteArrayOf(0x00), wantKind = INDICATION) ?: return null
        if (b.size < 3 || b[0].toInt() != 0) return null
        val pct = b[2].toInt() and 0xFF
        return if (pct <= 100) pct else null
    }

    fun getEqSlot(mac: String): Int? {
        val b = getConfig(mac, MOD_PEQ_GROUP) ?: return null
        if (b.size < 4 || b[2].toInt() != 0) return null
        val idx = b[3].toInt() and 0xFF
        activeEqSlot = idx
        return idx
    }

    fun setEqSlot(mac: String, slot: Int): ByteArray? {
        val rep = request(mac, OP_SET_CONFIG, byteArrayOf(0x00, 0x00, (slot and 0xFF).toByte()))
        if (rep != null) activeEqSlot = slot and 0xFF
        return rep
    }

    fun detectPeqLayout(mac: String): PeqLayout {
        peqLayout?.let { return it }
        val e401 = readNvKey(mac, NVKEY_PEQ_V3_AUDIO_PATH, maxLen = 64)
        val chipRaw = if (e401 == null || e401.size < 6) readNvKey(mac, 0x1002, maxLen = 64) else null
        val nvdmRaw = if (chipRaw != null) readNvKey(mac, 0x1001, maxLen = 16) else null
        val chipName = chipRaw?.toString(Charsets.US_ASCII)?.trim('\u0000')?.uppercase() ?: ""
        val nvdmVer = if (nvdmRaw != null && nvdmRaw.size >= 4) {
            ByteBuffer.wrap(nvdmRaw, 0, 4).order(ByteOrder.LITTLE_ENDIAN).int.toLong() and 0xFFFFFFFFL
        } else 0L
        val isV3 = (e401 != null && e401.size >= 6) ||
            (nvdmVer >= 2L && (chipName.contains("AB1565") || chipName.contains("AB1568") || chipName.contains("AB158")))
        val layout = if (isV3) {
            PeqLayout(true, NVKEY_PEQ_V3_AUDIO_PATH, NVKEY_PEQ_V3_SUBSET_BASE, NVKEY_PEQ_V3_COEF_CUSTOM_BASE, 0x01)
        } else {
            PeqLayout(false, NVKEY_PEQ_AUDIO_PATH, NVKEY_PEQ_SUBSET_BASE, NVKEY_PEQ_COEF_CUSTOM_BASE, 0x00)
        }
        peqLayout = layout
        return layout
    }

    fun peqNvKeys(mac: String, slot: Int = PeqDsp.APP_SLOT): PeqNvKeys {
        val layout = detectPeqLayout(mac)
        val nvOffset = if (layout.isV3 || slot == 0) 0 else slot
        return PeqNvKeys(
            isV3 = layout.isV3,
            nvOffset = nvOffset,
            audioPath = layout.audioPath,
            subsetBase = layout.subsetBase,
            ui = NVKEY_PEQ_UI_BASE + nvOffset,
            ext = NVKEY_PEQ_UI_EXT_BASE + nvOffset,
            peak = NVKEY_PEQ_UI_PEAK_BASE + nvOffset,
            coef = layout.coefCustomBase + nvOffset,
            rtLead = layout.rtLead
        )
    }

    private fun findPeqSubsetNvKey(mac: String, layout: PeqLayout): Pair<Int, ByteArray?> {
        var subsetNvKey = layout.subsetBase
        val audioPath = readNvKey(mac, layout.audioPath)
        if (audioPath != null && audioPath.size >= 6) {
            val count = (audioPath[0].toInt() and 0xFF) or ((audioPath[1].toInt() and 0xFF) shl 8)
            for (i in 0 until count) {
                val off = 2 + i * 4
                if (off + 4 <= audioPath.size) {
                    val pathId = (audioPath[off].toInt() and 0xFF) or ((audioPath[off + 1].toInt() and 0xFF) shl 8)
                    val targetKey = (audioPath[off + 2].toInt() and 0xFF) or ((audioPath[off + 3].toInt() and 0xFF) shl 8)
                    if (pathId == 0) {
                        subsetNvKey = targetKey
                        break
                    }
                }
            }
        }
        return subsetNvKey to readNvKey(mac, subsetNvKey)
    }

    private fun ensureSubsetCoefNvKey(mac: String, coefNvKey: Int) {
        if (coefNvKey in ensuredSubsetCoefs) return
        val layout = detectPeqLayout(mac)
        val (subsetNvKey, subsetRaw) = findPeqSubsetNvKey(mac, layout)
        if (subsetRaw == null || subsetRaw.size < 2) return
        val records = PeqDsp.parseSubsetRecords(subsetRaw)
        if (records.isEmpty()) return
        val targetLo = (coefNvKey and 0xFF).toByte()
        val targetHi = ((coefNvKey ushr 8) and 0xFF).toByte()
        for (rec in records) {
            val numItems = (rec[0].toInt() and 0xFF) or ((rec[1].toInt() and 0xFF) shl 8)
            for (j in 0 until numItems) {
                val off = 2 + j * 4
                if (off + 4 <= rec.size && rec[off + 2] == targetLo && rec[off + 3] == targetHi) {
                    ensuredSubsetCoefs.add(coefNvKey)
                    return
                }
            }
        }
        val newEntry = byteArrayOf(0x01, 0x00, 0x00, 0x00, targetLo, targetHi)
        val totalLen = 2 + records.sumOf { it.size } + newEntry.size
        val updated = ByteBuffer.allocate(totalLen).order(ByteOrder.LITTLE_ENDIAN).apply {
            putShort((records.size + 1).toShort())
            for (rec in records) put(rec)
            put(newEntry)
        }.array()
        if (writeNvKey(mac, subsetNvKey, updated) != null) {
            ensuredSubsetCoefs.add(coefNvKey)
        }
    }

    data class EqApplyResult(
        val ok: Boolean,
        val slot: Int,
        val preset: String,
        val peakDb: Double,
        val uiNvKeyHex: String,
        val coefNvKeyHex: String,
        val bands: List<EqBand>
    )

    fun applyCustomEq(
        mac: String,
        bands: List<EqBand>,
        presetName: String = "custom",
        categoryId: Int = 104,
        payloadId: Int = 104,
        slot: Int = PeqDsp.APP_SLOT,
        save: Boolean = true,
        activate: Boolean = true
    ): EqApplyResult {
        val norm = PeqDsp.normalizeBands(bands)
        val keys = peqNvKeys(mac, slot)
        val synth = PeqDsp.synthesizePayloads(norm, masterGainDb = 0.0, realtimeLead = keys.rtLead)
        val uiBytes = PeqDsp.buildUiData(norm)
        val extBytes = PeqDsp.buildUiExtData(categoryId, payloadId, 48000, norm.size, 0.0)

        if (activate) {
            if (activeEqSlot == null) getEqSlot(mac)
            if (activeEqSlot != slot) setEqSlot(mac, slot)
        }

        var rtRep = request(mac, OP_DSP_REALTIME_PEQ, synth.realtimePayload, timeoutMs = 2000L)
        if (rtRep == null || rtRep.isEmpty() || rtRep[0].toInt() != 0) {
            val altLead = if (keys.rtLead != 0) 0 else 1
            val altPayload = ByteArray(1 + synth.saveCoefPayload.size)
            altPayload[0] = altLead.toByte()
            System.arraycopy(synth.saveCoefPayload, 0, altPayload, 1, synth.saveCoefPayload.size)
            val altRep = request(mac, OP_DSP_REALTIME_PEQ, altPayload, timeoutMs = 2000L)
            if (altRep != null && altRep.isNotEmpty() && altRep[0].toInt() == 0) {
                rtRep = altRep
                peqLayout?.rtLead = altLead
            }
        }

        var coefOk = true
        var haOk = true
        if (save) {
            writeNvKey(mac, keys.ui, uiBytes)
            writeNvKey(mac, keys.ext, extBytes)
            val peakBytes = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN)
                .putInt((synth.peakDb * 100.0).roundToInt()).array()
            writeNvKey(mac, keys.peak, peakBytes)
            val coefRep = writeNvKey(mac, keys.coef, synth.saveCoefPayload)
            coefOk = coefRep != null && coefRep.isNotEmpty() && coefRep[0].toInt() == 0
            ensureSubsetCoefNvKey(mac, keys.coef)
            val haPl = byteArrayOf(0x00, (keys.coef and 0xFF).toByte(), ((keys.coef ushr 8) and 0xFF).toByte())
            val haRep = request(mac, OP_HOSTAUDIO_PEQ_SAVE_STATUS, haPl, timeoutMs = 2000L)
            haOk = haRep != null && haRep.isNotEmpty() && haRep[0].toInt() == 0
            if (activate) setEqSlot(mac, slot)
        }

        val rtOk = rtRep != null && rtRep.isNotEmpty() && rtRep[0].toInt() == 0
        return EqApplyResult(
            ok = (rtOk || !activate) && (!save || (coefOk && haOk)),
            slot = slot,
            preset = presetName,
            peakDb = (synth.peakDb * 100.0).roundToInt() / 100.0,
            uiNvKeyHex = "0x%04X".format(keys.ui),
            coefNvKeyHex = "0x%04X".format(keys.coef),
            bands = norm
        )
    }

    data class EqCurveResult(
        val slot: Int,
        val preset: String,
        val uiNvKeyHex: String,
        val coefNvKeyHex: String,
        val hasData: Boolean,
        val bypassed: Boolean,
        val bands: List<EqBand>
    )

    fun getEqCurve(mac: String, slotOverride: Int? = null): EqCurveResult {
        val targetSlot = slotOverride ?: getEqSlot(mac) ?: 0
        val keys = peqNvKeys(mac, if (targetSlot > 0) targetSlot else PeqDsp.APP_SLOT)
        if (targetSlot == 0) {
            return EqCurveResult(
                slot = 0,
                preset = "off",
                uiNvKeyHex = "0x%04X".format(keys.ui),
                coefNvKeyHex = "0x%04X".format(keys.coef),
                hasData = true,
                bypassed = true,
                bands = PeqDsp.normalizeBands(gains = List(10) { 0.0 })
            )
        }
        val raw = readNvKey(mac, keys.ui)
        val bands = PeqDsp.parseUiData(raw)?.take(10) ?: emptyList()
        val preset = PeqDsp.identifyPreset(bands, targetSlot)
        return EqCurveResult(
            slot = targetSlot,
            preset = preset,
            uiNvKeyHex = "0x%04X".format(keys.ui),
            coefNvKeyHex = "0x%04X".format(keys.coef),
            hasData = bands.isNotEmpty(),
            bypassed = false,
            bands = bands
        )
    }

    fun getVoiceAware(mac: String): Pair<Boolean, String> {
        val st = getCommon(mac, CFG_SIDETONE_ONOFF)
        val lv = getCommon(mac, CFG_SIDETONE_LEVEL)
        val enabled = st != null && st.size >= 4 && st[0].toInt() == 0 && st[3].toInt() != 0
        val lvlNum = if (lv != null && lv.size >= 5 && lv[0].toInt() == 0) {
            ByteBuffer.wrap(lv, 3, 2).order(ByteOrder.LITTLE_ENDIAN).short.toInt() and 0xFFFF
        } else 1
        return enabled to (VOICEAWARE_NAMES[lvlNum] ?: "low")
    }

    fun setVoiceAware(mac: String, enabled: Boolean, level: String?) {
        request(mac, OP_SET_COMMON_CFG, byteArrayOf(0x07, 0x00, if (enabled) 1 else 0))
        val num = level?.let { VOICEAWARE_LEVELS[it] }
        if (num != null) {
            val pl = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN)
                .putShort(CFG_SIDETONE_LEVEL.toShort()).putShort(num.toShort()).array()
            request(mac, OP_SET_COMMON_CFG, pl)
        }
    }

    fun getSmartAv(mac: String): Map<String, Any> {
        val b = request(mac, OP_SMART_SWITCH, u16le(0x00A9))
        if (b == null || b.size < 15 || b[0].toInt() != 0) {
            return mapOf("mode" to "audio", "aac" to 256, "sbc" to 53, "latency" to 150, "latency2" to 250)
        }
        val buf = ByteBuffer.wrap(b, 1, b.size - 1).slice().order(ByteOrder.LITTLE_ENDIAN)
        val aac = buf.getShort(2).toInt() and 0xFFFF
        val sbc = buf.getShort(4).toInt() and 0xFFFF
        val lat1 = buf.getInt(6)
        val lat2 = buf.getInt(10)
        val mode = if (aac == 197 && sbc == 46 && lat1 == 100 && lat2 == 250) "video" else "audio"
        return mapOf("mode" to mode, "aac" to aac, "sbc" to sbc, "latency" to lat1, "latency2" to lat2)
    }

    fun setSmartAv(mac: String, mode: String) {
        val p = SMART_AV_PRESETS[mode] ?: throw IllegalArgumentException("Invalid Smart Audio/Video mode: $mode")
        val pl = ByteBuffer.allocate(14).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(0x00A8)
            .putShort(p[0].toShort())
            .putShort(p[1].toShort())
            .putInt(p[2])
            .putInt(p[3])
            .array()
        request(mac, OP_SMART_SWITCH, pl)
    }

    fun getLrBalance(mac: String): Triple<Boolean, Int, Int> {
        val b = request(mac, OP_GET_LR_BALANCE)
        if (b == null || b.size < 3 || b[0].toInt() != 0) return Triple(false, 0, BALANCE_CENTER)
        val en = b[1].toInt() != 0
        val lvl = b[2].toInt() and 0xFF
        return Triple(en, lvl - BALANCE_CENTER, lvl)
    }

    fun setLrBalance(mac: String, enabled: Boolean, offset: Int) {
        val lvl = (BALANCE_CENTER + offset).coerceIn(BALANCE_MIN, BALANCE_MAX)
        request(mac, OP_SET_LR_BALANCE, byteArrayOf(if (enabled) 1 else 0, lvl.toByte()))
    }

    fun getAssistant(mac: String): String {
        val data = readNvKey(mac, NVKEY_VA_INDEX, 100) ?: return "native"
        if (data.isEmpty()) return "native"
        return AI_NAMES[data[0].toInt() and 0xFF] ?: "native"
    }

    fun setAssistant(mac: String, mode: String) {
        val idx = AI_MODES[mode] ?: throw IllegalArgumentException("Invalid assistant mode: $mode")
        writeNvKey(mac, NVKEY_VA_INDEX, byteArrayOf(idx.toByte()))
    }

    fun getVoicePrompts(mac: String): String {
        val b = getCommon(mac, CFG_VP_LANG_INDEX) ?: return "off"
        if (b.size < 4 || b[0].toInt() != 0) return "off"
        return if ((b[3].toInt() and 0xFF) == 0xFF) "tone" else "voice"
    }

    fun setVoicePrompts(mac: String, mode: String) {
        when (mode) {
            "off" -> request(mac, OP_SET_CONFIG, byteArrayOf(0x01, 0x00, 0x00))
            "tone" -> request(mac, OP_SET_COMMON_CFG, byteArrayOf(0x09, 0x00, 0xFF.toByte()))
            "voice" -> request(mac, OP_SET_COMMON_CFG, byteArrayOf(0x09, 0x00, 0x00))
            else -> throw IllegalArgumentException("Invalid voice-prompts mode: $mode")
        }
    }

    fun getLeAudio(mac: String): Boolean {
        val b = request(mac, OP_WRITE_HM_CMD, byteArrayOf(0xAA.toByte(), 0xB1.toByte(), 0x03, 0x00, HM_FEATURE_LE_AUDIO.toByte(), 0x00))
            ?: return false
        for (i in 0 until b.size - 6) {
            if (b[i] == 0xAA.toByte() && b[i + 1] == 0xB1.toByte()) {
                return b[i + 6].toInt() != 0
            }
        }
        return false
    }

    fun setLeAudio(mac: String, enabled: Boolean) {
        request(
            mac,
            OP_WRITE_HM_CMD,
            byteArrayOf(0xAA.toByte(), 0xB1.toByte(), 0x04, 0x01, HM_FEATURE_LE_AUDIO.toByte(), 0x01, if (enabled) 1 else 0)
        )
    }

    fun getMaxVolume(mac: String): Boolean {
        val b = request(mac, OP_GET_SAFE_SOUND) ?: return false
        return b.size >= 2 && b[0].toInt() == 0 && b[1].toInt() != 0
    }

    fun setMaxVolume(mac: String, enabled: Boolean) {
        request(mac, OP_SET_SAFE_SOUND, byteArrayOf(if (enabled) 1 else 0))
    }

    fun getAutoOff(mac: String): Pair<Boolean, Int> {
        val b = getCommon(mac, CFG_AUTO_POWER_OFF) ?: return true to 30
        if (b.size < 7 || b[0].toInt() != 0) return true to 30
        val buf = ByteBuffer.wrap(b, 3, 4).order(ByteOrder.LITTLE_ENDIAN)
        val en = buf.short.toInt() != 0
        val sec = buf.short.toInt() and 0xFFFF
        return en to (sec / 60)
    }

    fun setAutoOff(mac: String, enabled: Boolean, minutes: Int) {
        val mins = minutes.coerceIn(0, 1080)
        val sec = mins * 60
        val pl = ByteBuffer.allocate(6).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(CFG_AUTO_POWER_OFF.toShort())
            .putShort(if (enabled) 1 else 0)
            .putShort(sec.toShort())
            .array()
        request(mac, OP_SET_COMMON_CFG, pl)
    }

    fun getDeviceColor(mac: String): Int? {
        val b = request(mac, OP_DEVICE_COLOR, wantKind = INDICATION) ?: return null
        if (b.size < 2 || b[0].toInt() != 0) return null
        return b[1].toInt() and 0xFF
    }

    fun getSerialNumber(mac: String): Pair<String?, String?> {
        val pl = ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN)
            .putShort(NVKEY_SERIAL.toShort()).putShort(0x03E8).array()
        val b = request(mac, OP_GET_SERIAL, pl) ?: return null to null
        if (b.size < 10 || b[0].toInt() != 0) return null to null
        val totalLen = (b[3].toInt() and 0xFF) or ((b[4].toInt() and 0xFF) shl 8)
        val end = minOf(b.size, 5 + totalLen)
        var pos = 9
        val fields = ArrayList<String>()
        while (pos < end) {
            val flen = b[pos].toInt() and 0xFF
            pos++
            if (flen == 0 || pos + flen > end) break
            fields.add(String(b, pos, flen, Charsets.US_ASCII))
            pos += flen
        }
        return fields.getOrNull(0) to fields.getOrNull(1)
    }

    fun findMe(mac: String, enable: Boolean = true, blink: Boolean = true, ring: Boolean = true, target: Int = 0x01): Boolean {
        val pl = byteArrayOf(
            if (enable && blink) 1 else 0,
            if (enable && ring) 1 else 0,
            (target and 0xFF).toByte()
        )
        val rep = request(mac, OP_FIND_ME, pl, timeoutMs = 1200L)
        return rep != null && rep.isNotEmpty() && rep[0].toInt() == 0
    }

    fun shutDown(mac: String) {
        try {
            request(mac, OP_MMI_KEY_EVENT, u16le(KEY_POWER_OFF), timeoutMs = 1200L)
        } catch (_: Exception) {
        } finally {
            release()
        }
    }
}
