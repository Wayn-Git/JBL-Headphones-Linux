package io.github.wayngit.jbl770nc

import java.math.BigDecimal
import java.math.RoundingMode
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

data class EqBand(
    val enable: Boolean = true,
    val type: Int = 2,
    val freq: Double,
    val gain: Double,
    val q: Double = 1.0,
    val bw: Double = freq / q
)

data class EqPresetSpec(
    val key: String,
    val name: String,
    val category: Int,
    val payloadId: Int,
    val gains: List<Double>
)

data class PeqSynthesisResult(
    val realtimePayload: ByteArray,
    val saveCoefPayload: ByteArray,
    val peakDb: Double
)

/**
 * Bit-for-bit Kotlin port of jbl.py's Airoha 24-bit fixed-point PEQ biquad synthesizer
 * (matching libnative-peq.so Q23/Q22/Q18 scaling for 44.1 kHz and 48 kHz).
 */
object PeqDsp {
    const val APP_SLOT = 3
    const val GAIN_MIN = -6.0
    const val GAIN_MAX = 6.0

    val STANDARD_FREQS = listOf(
        32.0, 64.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0
    )

    val OFFICIAL_PRESETS: Map<String, EqPresetSpec> = linkedMapOf(
        "studio" to EqPresetSpec("studio", "STUDIO", 7, 20, listOf(-2.0, -1.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)),
        "bass" to EqPresetSpec("bass", "BASS", 3, 3, listOf(4.0, 4.0, 3.0, 2.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0)),
        "club" to EqPresetSpec("club", "CLUB", 6, 19, listOf(1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0)),
        "extreme_bass" to EqPresetSpec("extreme_bass", "EXTREME BASS", 9, 8, listOf(4.0, 4.5, 4.5, 3.5, -1.0, 0.0, 0.0, 2.0, 2.0, 0.0)),
        "vocal" to EqPresetSpec("vocal", "VOCAL", 2, 2, listOf(-1.5, -3.0, -3.0, 1.0, 3.5, 3.5, 3.0, 1.5, 0.0, -1.5)),
        "jazz" to EqPresetSpec("jazz", "JAZZ", 1, 1, listOf(4.0, 2.0, 1.0, 2.5, -1.5, -1.5, 0.0, 1.0, 2.0, 4.0))
    )

    private fun round2(v: Double): Double {
        if (!v.isFinite()) return 0.0
        return BigDecimal.valueOf(v).setScale(2, RoundingMode.HALF_EVEN).toDouble()
    }

    fun normalizePresetName(raw: String): String {
        val k = raw.trim().lowercase().replace("-", "_").replace(" ", "_")
        return if (k == "extremebass") "extreme_bass" else k
    }

    fun presetBands(presetKey: String): List<EqBand> {
        val spec = OFFICIAL_PRESETS[normalizePresetName(presetKey)] ?: OFFICIAL_PRESETS["studio"]!!
        return STANDARD_FREQS.mapIndexed { idx, fc ->
            EqBand(enable = true, type = 2, freq = fc, gain = spec.gains[idx], q = 1.0, bw = fc)
        }
    }

    fun normalizeBands(
        bands: List<EqBand>? = null,
        freqs: List<Double>? = null,
        gains: List<Double>? = null,
        qs: List<Double>? = null
    ): List<EqBand> {
        return List(10) { i ->
            val raw = bands?.getOrNull(i)
            val fc = (freqs?.getOrNull(i) ?: raw?.freq ?: STANDARD_FREQS[i]).coerceIn(20.0, 20000.0)
            val g = round2(gains?.getOrNull(i) ?: raw?.gain ?: 0.0).coerceIn(GAIN_MIN, GAIN_MAX)
            val q = round2(qs?.getOrNull(i) ?: raw?.q ?: 1.0).coerceIn(0.25, 10.0)
            val bw = round2(fc / q)
            EqBand(
                enable = raw?.enable ?: true,
                type = raw?.type ?: 2,
                freq = round2(fc),
                gain = g,
                q = q,
                bw = bw
            )
        }
    }

    fun identifyPreset(bands: List<EqBand>, slot: Int): String {
        if (slot == 0) return "off"
        if (slot == 1) return "slot1"
        if (bands.size != 10) return "custom"
        for ((key, spec) in OFFICIAL_PRESETS) {
            val match = bands.indices.all { i ->
                abs(bands[i].gain - spec.gains[i]) <= 0.06 &&
                    abs(bands[i].freq - STANDARD_FREQS[i]) <= 1.0
            }
            if (match) return key
        }
        return "custom"
    }

    private fun quant24(value: Double, qbits: Int): Int {
        val scaled = value * (1 shl qbits).toDouble() + 0.5
        return when {
            scaled <= -8388608.0 -> -8388608
            scaled >= 8388607.0 -> 8388607
            else -> floor(scaled).toInt()
        }
    }

    private data class Biquad(val b0: Double, val b1: Double, val b2: Double, val a1: Double, val a2: Double)

    private fun peakingBiquad(fc: Double, gainDb: Double, bw: Double, fs: Double): Biquad {
        if (fc <= 0.0 || fc >= fs * 0.499 || bw <= 0.0) return Biquad(1.0, 0.0, 0.0, 0.0, 0.0)
        val q = fc / bw
        val w0 = 2.0 * PI * fc / fs
        val a = 10.0.pow(gainDb / 40.0)
        val alpha = sin(w0) / (2.0 * q)
        val a0 = 1.0 + alpha / a
        val b0 = (1.0 + alpha * a) / a0
        val b1 = (-2.0 * cos(w0)) / a0
        val b2 = (1.0 - alpha * a) / a0
        val a2 = (1.0 - alpha / a) / a0
        return Biquad(b0, b1, b2, b1, a2)
    }

    private fun evalMag(biquads: List<Biquad>, freq: Double, fs: Double): Double {
        val w = 2.0 * PI * freq / fs
        val c1 = cos(w)
        val s1 = sin(w)
        val c2 = 2.0 * c1 * c1 - 1.0
        val s2 = 2.0 * s1 * c1
        var mag2 = 1.0
        for (b in biquads) {
            val nr = b.b0 + b.b1 * c1 + b.b2 * c2
            val ni = -b.b1 * s1 - b.b2 * s2
            val dr = 1.0 + b.a1 * c1 + b.a2 * c2
            val di = -b.a1 * s1 - b.a2 * s2
            val den = dr * dr + di * di
            if (den > 1e-30) mag2 *= (nr * nr + ni * ni) / den
        }
        return sqrt(mag2)
    }

    private fun peakResponseMag(biquads: List<Biquad>, centers: List<Double>, fs: Double): Double {
        val nyquist = (fs / 2.0).toInt()
        val freqs = HashSet<Int>(nyquist / 8 + centers.size * 84)
        var f = 0
        while (f < nyquist) {
            freqs.add(f)
            f += 8
        }
        for (f0 in centers) {
            val ci = f0.roundToInt()
            val lo = max(0, ci - 40)
            val hi = min(nyquist, ci + 41)
            for (x in lo until hi) freqs.add(x)
        }
        var peak = 0.0
        var peakF = 0
        for (freq in freqs) {
            val m = evalMag(biquads, freq.toDouble(), fs)
            if (m > peak) {
                peak = m
                peakF = freq
            }
        }
        for (freq in max(0, peakF - 16) until min(nyquist, peakF + 17)) {
            val m = evalMag(biquads, freq.toDouble(), fs)
            if (m > peak) peak = m
        }
        return max(peak, 1e-6)
    }

    private fun synthesizeRateStruct(
        rateId: Int,
        fs: Double,
        bands: List<EqBand>,
        masterGainDb: Double = 0.0
    ): Pair<ByteArray, Double> {
        val enabled = bands.filter { it.enable }.ifEmpty { normalizeBands() }
        val biquads = enabled.map { peakingBiquad(it.freq, it.gain, it.bw, fs) }
        val centers = enabled.map { it.freq }
        val peakMag = peakResponseMag(biquads, centers, fs)
        val peakDb = 20.0 * log10(peakMag)
        val peakScale = if (peakMag > 4.0) peakMag * 0.25 else 1.0

        val shorts = ArrayList<Int>(1 + biquads.size * 10 + 2)
        shorts.add(biquads.size)
        var prodDiv = 1.0
        val cumStages = ArrayList<Biquad>()

        for ((idx, b) in biquads.withIndex()) {
            val maxCoef = max(abs(b.b0), max(abs(0.5 * b.b1), abs(b.b2)))
            var divK: Double
            if (idx == 0) {
                divK = peakScale * maxCoef * 1.19
                val h0Peak = peakResponseMag(listOf(b), listOf(centers[0]), fs)
                if ((h0Peak / max(divK, 1e-12)) > 4.0) {
                    divK = peakScale * max(1.0, maxCoef) * 1.19
                }
                prodDiv *= divK
            } else {
                divK = maxCoef
                cumStages.add(b)
                val chain = ArrayList<Biquad>(1 + cumStages.size).apply {
                    add(biquads[0])
                    addAll(cumStages)
                }
                if ((peakResponseMag(chain, centers.subList(0, idx + 1), fs) / max(prodDiv * divK, 1e-12)) > 1.0) {
                    divK = max(1.0, divK)
                }
                prodDiv *= divK
            }

            val words = intArrayOf(
                quant24(b.b0 / divK, 23) shl 8,
                quant24(b.b1 / divK, 22) shl 8,
                quant24(b.b2 / divK, 23) shl 8,
                quant24(b.a1, 22) shl 8,
                quant24(b.a2, 23) shl 8
            )
            for (w in words) {
                shorts.add((w ushr 16) and 0xFFFF)
                shorts.add(w and 0xFFFF)
            }
        }

        var rescalingDb = masterGainDb
        val magCap: Double
        if (peakMag <= 8.0) {
            val maxHeadroom = 18.0618 - peakDb
            if (maxHeadroom < rescalingDb) rescalingDb = maxHeadroom
            magCap = 1.0
        } else {
            magCap = 8.0 / peakMag
        }
        val outputGain = 10.0.pow(rescalingDb / 20.0) * prodDiv * magCap
        val rescaleI32 = quant24(outputGain, 18) shl 8
        shorts.add((rescaleI32 ushr 16) and 0xFFFF)
        shorts.add(rescaleI32 and 0xFFFF)

        val buf = ByteBuffer.allocate(4 + shorts.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        buf.putShort(rateId.toShort())
        buf.putShort(shorts.size.toShort())
        for (s in shorts) buf.putShort(s.toShort())
        return buf.array() to peakDb
    }

    fun synthesizePayloads(
        bands: List<EqBand>,
        masterGainDb: Double = 0.0,
        realtimeLead: Int = 0x01
    ): PeqSynthesisResult {
        val (c441, p441) = synthesizeRateStruct(1, 44100.0, bands, masterGainDb)
        val (c480, p480) = synthesizeRateStruct(2, 48000.0, bands, masterGainDb)
        val body = ByteBuffer.allocate(4 + c441.size + c480.size).order(ByteOrder.LITTLE_ENDIAN).apply {
            putShort(2)
            putShort(0)
            put(c441)
            put(c480)
        }.array()
        val rt = ByteArray(1 + body.size)
        rt[0] = (realtimeLead and 0xFF).toByte()
        System.arraycopy(body, 0, rt, 1, body.size)
        return PeqSynthesisResult(rt, body, max(p441, p480))
    }

    fun buildUiData(bands: List<EqBand>): ByteArray {
        val norm = normalizeBands(bands)
        val buf = ByteBuffer.allocate(5 + norm.size * 18).order(ByteOrder.LITTLE_ENDIAN)
        buf.put(byteArrayOf(1, 0, 0, 0, 0))
        for (b in norm) {
            buf.put(if (b.enable) 1.toByte() else 0.toByte())
            buf.put((b.type and 0xFF).toByte())
            buf.putInt((b.freq * 100.0).roundToInt())
            buf.putInt((b.gain * 100.0).roundToInt())
            buf.putInt((b.bw * 100.0).roundToInt())
            buf.putInt((b.q * 100.0).roundToInt())
        }
        return buf.array()
    }

    fun buildUiExtData(
        categoryId: Int = 104,
        payloadId: Int = 104,
        sampleRate: Int = 48000,
        bandCount: Int = 10,
        masterGainDb: Double = 0.0
    ): ByteArray {
        return ByteBuffer.allocate(18).order(ByteOrder.LITTLE_ENDIAN).apply {
            putInt(categoryId)
            putInt(payloadId)
            putInt(sampleRate)
            putShort(bandCount.toShort())
            putInt((masterGainDb * 100.0).roundToInt())
        }.array()
    }

    fun parseUiData(data: ByteArray?): List<EqBand>? {
        if (data == null || data.size < 23) return null
        val buf = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN)
        val out = ArrayList<EqBand>()
        var off = 5
        while (off + 18 <= data.size) {
            val en = data[off].toInt() != 0
            val type = data[off + 1].toInt() and 0xFF
            val freq = round2(buf.getInt(off + 2) / 100.0)
            val gain = round2(buf.getInt(off + 6) / 100.0)
            val bw = round2(buf.getInt(off + 10) / 100.0)
            val q = round2(buf.getInt(off + 14) / 100.0)
            out.add(EqBand(en, type, freq, gain, q, bw))
            off += 18
        }
        return out
    }

    fun parseSubsetRecords(raw: ByteArray?): List<ByteArray> {
        if (raw == null || raw.size < 2) return emptyList()
        val count = (raw[0].toInt() and 0xFF) or ((raw[1].toInt() and 0xFF) shl 8)
        var off = 2
        val records = ArrayList<ByteArray>()
        for (i in 0 until count) {
            if (off + 2 > raw.size) break
            val numItems = (raw[off].toInt() and 0xFF) or ((raw[off + 1].toInt() and 0xFF) shl 8)
            val recLen = 2 + numItems * 4
            if (numItems <= 0 || off + recLen > raw.size) break
            records.add(raw.copyOfRange(off, off + recLen))
            off += recLen
        }
        return records
    }
}

