package io.github.wayngit.jbl770nc

import android.annotation.SuppressLint
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.bluetooth.BluetoothManager
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.os.Build
import android.os.SystemClock
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import android.view.KeyEvent
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

object JblNotifications {
    private const val CH_STATUS = "jbl_status"
    private const val CH_ALERTS = "jbl_alerts"
    const val ID_STATUS = 7701
    private const val ID_LOW_BAT = 7702
    private const val ID_VOL_GUARD = 7703
    private const val ID_APP_UPDATE = 7704

    const val ACTION_ANC = "io.github.wayngit.jbl770nc.ACTION_ANC"
    const val ACTION_HANDOFF_PC = "io.github.wayngit.jbl770nc.ACTION_HANDOFF_PC"
    const val EXTRA_MODE = "mode"

    @Volatile private var lastBattery: Int? = null
    @Volatile private var lastAnc: String = "on"
    @Volatile private var alerted20 = false
    @Volatile private var alerted10 = false
    @Volatile private var lastNotifiedUpdateVersion: String? = null
    @Volatile var onReleaseRequested: (() -> Unit)? = null

    fun currentAnc(): String = lastAnc

    fun ensureChannels(ctx: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(CH_STATUS, "JBL Headset Controls", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Live battery and quick ANC controls for JBL Tune 770NC"
            }
        )
        nm.createNotificationChannel(
            NotificationChannel(CH_ALERTS, "JBL Headset Alerts", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Low battery alerts (<= 20% / <= 10%) and volume guard warnings"
            }
        )
    }

    @SuppressLint("MissingPermission")
    fun buildStatusNotification(ctx: Context): android.app.Notification {
        ensureChannels(ctx)
        val openIntent = PendingIntent.getActivity(
            ctx, 0, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        fun ancAction(reqCode: Int, label: String, mode: String): NotificationCompat.Action {
            val pi = PendingIntent.getBroadcast(
                ctx, reqCode,
                Intent(ctx, JblNotificationReceiver::class.java).setAction(ACTION_ANC).putExtra(EXTRA_MODE, mode),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            return NotificationCompat.Action.Builder(0, label, pi).build()
        }

        val handoffPi = PendingIntent.getBroadcast(
            ctx, 4,
            Intent(ctx, JblNotificationReceiver::class.java).setAction(ACTION_HANDOFF_PC),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val batText = lastBattery?.let { "$it% Battery" } ?: "Connected"
        val ancText = when (lastAnc) {
            "on" -> "ANC On"
            "ambient" -> "Ambient Aware"
            "talkthru" -> "TalkThru"
            else -> "ANC Off"
        }

        return NotificationCompat.Builder(ctx, CH_STATUS)
            .setSmallIcon(R.drawable.ic_stat_jbl)
            .setColor(0xFFFF4D00.toInt())
            .setContentTitle("JBL Tune 770NC · $batText")
            .setContentText("Mode: $ancText")
            .setContentIntent(openIntent)
            .setOngoing(false)
            .setOnlyAlertOnce(true)
            .addAction(ancAction(1, "ANC", "on"))
            .addAction(ancAction(2, "Ambient", "ambient"))
            .addAction(ancAction(3, "TalkThru", "talkthru"))
            .addAction(NotificationCompat.Action.Builder(0, "To PC", handoffPi).build())
            .build()
    }

    @SuppressLint("MissingPermission")
    fun updateStatus(ctx: Context, battery: Int?, anc: String?) {
        ensureChannels(ctx)
        if (battery != null) lastBattery = battery
        if (anc != null) {
            lastAnc = anc
            ctx.getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
                .edit().putString("last_anc", anc).apply()
            requestTileRefresh(ctx)
        }

        val notif = buildStatusNotification(ctx)

        try {
            NotificationManagerCompat.from(ctx).notify(ID_STATUS, notif)
        } catch (_: SecurityException) {
        }

        val pct = lastBattery ?: return
        if (pct > 25) {
            alerted20 = false
            alerted10 = false
        } else if (pct <= 10 && !alerted10) {
            alerted10 = true
            alerted20 = true
            sendLowBattery(ctx, pct)
        } else if (pct <= 20 && !alerted20) {
            alerted20 = true
            sendLowBattery(ctx, pct)
        }
    }

    @SuppressLint("MissingPermission")
    private fun sendLowBattery(ctx: Context, pct: Int) {
        val openIntent = PendingIntent.getActivity(
            ctx, 10, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notif = NotificationCompat.Builder(ctx, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_jbl)
            .setColor(0xFFFF4D00.toInt())
            .setContentTitle("JBL Tune 770NC Low Battery ($pct%)")
            .setContentText(if (pct <= 10) "Critical battery — plug in USB-C right away." else "Plug in USB-C soon to avoid shutdown.")
            .setContentIntent(openIntent)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(ID_LOW_BAT, notif)
        } catch (_: SecurityException) {
        }
    }

    @SuppressLint("MissingPermission")
    fun sendVolumeGuardAlert(ctx: Context, thresholdPct: Int, limitMinutes: Int) {
        ensureChannels(ctx)
        val openIntent = PendingIntent.getActivity(
            ctx, 11, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notif = NotificationCompat.Builder(ctx, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_jbl)
            .setColor(0xFFFF4D00.toInt())
            .setContentTitle("High listening volume ($thresholdPct%+)")
            .setContentText("Audio played above $thresholdPct% for $limitMinutes min. Consider lowering volume.")
            .setContentIntent(openIntent)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(ID_VOL_GUARD, notif)
        } catch (_: SecurityException) {
        }
    }

    @SuppressLint("MissingPermission")
    fun sendAppUpdateAvailable(ctx: Context, version: String) {
        if (lastNotifiedUpdateVersion == version) return
        lastNotifiedUpdateVersion = version
        ensureChannels(ctx)
        val openIntent = PendingIntent.getActivity(
            ctx, 12, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notif = NotificationCompat.Builder(ctx, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_jbl)
            .setColor(0xFFFF4D00.toInt())
            .setContentTitle("Tune 770NC update v$version available")
            .setContentText("Tap to download and install the update inside the app.")
            .setContentIntent(openIntent)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(ID_APP_UPDATE, notif)
        } catch (_: SecurityException) {
        }
    }

    fun clearStatus(ctx: Context) {
        try {
            NotificationManagerCompat.from(ctx).cancel(ID_STATUS)
        } catch (_: SecurityException) {
        }
    }

    fun nextAncMode(ctx: Context? = null): String {
        val cur = ctx?.getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
            ?.getString("last_anc", lastAnc) ?: lastAnc
        return when (cur) {
            "on" -> "ambient"
            "ambient" -> "talkthru"
            "talkthru" -> "off"
            else -> "on"
        }
    }

    fun requestTileRefresh(ctx: Context) {
        try {
            TileService.requestListeningState(ctx, ComponentName(ctx, JblAncTileService::class.java))
        } catch (_: Exception) {
        }
    }
}

class JblNotificationReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                when (action) {
                    JblNotifications.ACTION_ANC -> {
                        val mode = intent.getStringExtra(JblNotifications.EXTRA_MODE) ?: return@launch
                        val bm = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
                        val client = JblRaceClient(bm?.adapter)
                        try {
                            val prefs = context.getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
                            val mac = client.findJblAddress(prefs.getString("address", null))
                            if (mac != null) {
                                val res = client.setAncMode(mac, mode)
                                JblNotifications.updateStatus(context, null, res.actualMode ?: mode)
                            }
                        } finally {
                            client.release()
                        }
                    }
                    JblNotifications.ACTION_HANDOFF_PC -> {
                        JblNotifications.onReleaseRequested?.invoke()
                        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
                        if (am != null) {
                            val now = SystemClock.uptimeMillis()
                            am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_MEDIA_PAUSE, 0))
                            am.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, KeyEvent.KEYCODE_MEDIA_PAUSE, 0))
                        }
                        val prefs = context.getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
                        val cfgStr = prefs.getString("config_json", null)
                        val base = if (cfgStr != null) {
                            try { JSONObject(cfgStr).optString("pc_bridge_url", "") } catch (_: Exception) { "" }
                        } else ""
                        if (base.isNotBlank()) {
                            try {
                                val conn = (URL("${base.trimEnd('/')}/api/handoff/to-pc").openConnection() as HttpURLConnection).apply {
                                    requestMethod = "POST"
                                    connectTimeout = 2500
                                    readTimeout = 2500
                                    doOutput = true
                                    setRequestProperty("Content-Type", "application/json")
                                }
                                conn.outputStream.use { it.write("{}".toByteArray()) }
                                conn.responseCode
                                conn.disconnect()
                            } catch (_: Exception) {
                            }
                        }
                    }
                }
            } catch (_: Exception) {
            } finally {
                pending.finish()
            }
        }
    }
}

class JblAncTileService : TileService() {
    override fun onStartListening() {
        super.onStartListening()
        val cur = getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
            .getString("last_anc", JblNotifications.currentAnc()) ?: "on"
        syncTileUi(cur)
    }

    override fun onClick() {
        super.onClick()
        val next = JblNotifications.nextAncMode(this)
        syncTileUi(next)
        CoroutineScope(Dispatchers.IO).launch {
            val bm = getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
            val client = JblRaceClient(bm?.adapter)
            try {
                val prefs = getSharedPreferences("jbl770nc_prefs", Context.MODE_PRIVATE)
                val mac = client.findJblAddress(prefs.getString("address", null))
                if (mac != null) {
                    val res = client.setAncMode(mac, next)
                    val eff = res.actualMode ?: next
                    JblNotifications.updateStatus(this@JblAncTileService, null, eff)
                }
            } catch (_: Exception) {
            } finally {
                client.release()
            }
        }
    }

    private fun syncTileUi(mode: String) {
        qsTile?.apply {
            label = "JBL ANC"
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                subtitle = when (mode) {
                    "on" -> "ANC On"
                    "ambient" -> "Ambient"
                    "talkthru" -> "TalkThru"
                    else -> "Off"
                }
            }
            state = if (mode == "off") Tile.STATE_INACTIVE else Tile.STATE_ACTIVE
            updateTile()
        }
    }
}
