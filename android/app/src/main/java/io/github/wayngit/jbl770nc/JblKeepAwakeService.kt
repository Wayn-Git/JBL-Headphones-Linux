package io.github.wayngit.jbl770nc

import android.annotation.SuppressLint
import android.app.Service
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Build
import android.os.IBinder
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject
import kotlin.math.max

/**
 * Keeps connected JBL Tune 770NC headphones awake by sending brief silent A2DP audio pulses
 * when connected and idle, preventing the headset's Auto Power Off timer from shutting down.
 */
class JblKeepAwakeService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var loopJob: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        promoteToForeground()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        promoteToForeground()
        if (loopJob == null || loopJob?.isActive != true) {
            loopJob = scope.launch {
                var lastPulseAt = 0L
                while (isActive) {
                    val prefs = getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
                    if (!isKeepAwakeEnabled(prefs) || prefs.getBoolean("manual_handoff_pc", false)) {
                        stopSelf()
                        break
                    }
                    if (!isAudioHeadsetConnected(this@JblKeepAwakeService)) {
                        stopSelf()
                        break
                    }

                    val autoOffSecs = prefs.getInt("auto_off_seconds", 300)
                    val autoOffEnabled = prefs.getBoolean("auto_off_enabled", true)
                    val intervalMs = if (autoOffEnabled && autoOffSecs > 0) {
                        (autoOffSecs * 450L).coerceIn(18_000L, 45_000L)
                    } else {
                        45_000L
                    }

                    val now = android.os.SystemClock.elapsedRealtime()
                    if (now - lastPulseAt >= intervalMs) {
                        val am = getSystemService(Context.AUDIO_SERVICE) as? AudioManager
                        val busy = am != null && (am.isMusicActive || am.mode != AudioManager.MODE_NORMAL)
                        if (!busy) {
                            sendSilentAudioPulse()
                        }
                        lastPulseAt = android.os.SystemClock.elapsedRealtime()
                    }
                    delay(5000L)
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        loopJob?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    private fun promoteToForeground() {
        try {
            JblNotifications.ensureChannels(this)
            val notif = JblNotifications.buildStatusNotification(this)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    JblNotifications.ID_STATUS,
                    notif,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                )
            } else {
                startForeground(JblNotifications.ID_STATUS, notif)
            }
        } catch (_: Throwable) {
            stopSelf()
        }
    }

    companion object {
        fun isKeepAwakeEnabled(prefs: android.content.SharedPreferences): Boolean {
            val raw = prefs.getString("config_json", null) ?: return true
            return try {
                JSONObject(raw).optBoolean("keep_awake_connected", true)
            } catch (_: Exception) {
                true
            }
        }

        @SuppressLint("MissingPermission")
        fun isAudioHeadsetConnected(ctx: Context): Boolean {
            val bm = ctx.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager ?: return false
            return try {
                val a2dp = bm.getConnectedDevices(BluetoothProfile.A2DP)
                a2dp.any { dev ->
                    val name = dev.name.orEmpty()
                    name.contains("jbl", ignoreCase = true) || name.contains("770", ignoreCase = true)
                } || a2dp.isNotEmpty()
            } catch (_: SecurityException) {
                false
            } catch (_: Exception) {
                false
            }
        }

        fun sendSilentAudioPulse() {
            val sr = 48000
            val frames = (sr * 0.6).toInt()
            val pcm = ShortArray(frames * 2)
            val minBytes = AudioTrack.getMinBufferSize(
                sr,
                AudioFormat.CHANNEL_OUT_STEREO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            val track = try {
                AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                            .build()
                    )
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(sr)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                            .build()
                    )
                    .setBufferSizeInBytes(max(pcm.size * 2, minBytes))
                    .setTransferMode(AudioTrack.MODE_STATIC)
                    .build()
            } catch (_: Throwable) {
                return
            }
            try {
                track.write(pcm, 0, pcm.size)
                track.play()
                Thread.sleep(620L)
            } catch (_: Throwable) {
            } finally {
                try { track.stop() } catch (_: Throwable) {}
                try { track.release() } catch (_: Throwable) {}
            }
        }

        fun sync(ctx: Context, active: Boolean) {
            val intent = Intent(ctx, JblKeepAwakeService::class.java)
            try {
                if (active) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        ctx.startForegroundService(intent)
                    } else {
                        ctx.startService(intent)
                    }
                } else {
                    ctx.stopService(intent)
                }
            } catch (_: Throwable) {
            }
        }
    }
}
