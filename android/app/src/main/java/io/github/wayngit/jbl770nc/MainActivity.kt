package io.github.wayngit.jbl770nc

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothA2dp
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothHeadset
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.webkit.WebViewAssetLoader
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var router: ApiRouter
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val mainHandler = Handler(Looper.getMainLooper())

    private var fileUploadCallback: ValueCallback<Array<Uri>>? = null
    private var pendingExportJson: String? = null

    private val fileChooserLauncher = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val cb = fileUploadCallback
        fileUploadCallback = null
        cb?.onReceiveValue(if (uri != null) arrayOf(uri) else emptyArray())
    }

    private val exportBackupLauncher = registerForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { uri ->
        val json = pendingExportJson
        pendingExportJson = null
        if (uri != null && json != null) {
            try {
                contentResolver.openOutputStream(uri)?.use { it.write(json.toByteArray(Charsets.UTF_8)) }
            } catch (_: Exception) {
            }
        }
    }

    // Polite RFCOMM release 2.5s after backgrounding so Arch Linux never hits Errno 111
    private val releaseRunnable = Runnable {
        scope.launch { router.releaseRfcomm() }
    }

    private var hadBtPermissionAtLaunch = false
    private lateinit var rootContainer: FrameLayout
    private var safeTopPx = 0f
    private var safeBottomPx = 0f
    private var safeLeftPx = 0f
    private var safeRightPx = 0f
    private var btReceiverRegistered = false

    private val btStateReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            val action = intent?.action ?: return
            when (action) {
                BluetoothDevice.ACTION_ACL_CONNECTED -> {
                    val dev = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                        intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java)
                    } else {
                        @Suppress("DEPRECATION")
                        intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE)
                    }
                    router.onBluetoothDeviceConnected(dev?.address)
                }
                BluetoothA2dp.ACTION_CONNECTION_STATE_CHANGED,
                BluetoothHeadset.ACTION_CONNECTION_STATE_CHANGED -> {
                    val st = intent.getIntExtra(BluetoothProfile.EXTRA_STATE, -1)
                    if (st == BluetoothProfile.STATE_CONNECTED) {
                        val dev = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                            intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java)
                        } else {
                            @Suppress("DEPRECATION")
                            intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE)
                        }
                        router.onBluetoothDeviceConnected(dev?.address)
                    }
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        configureSystemBars()
        hadBtPermissionAtLaunch = hasBluetoothPermission()
        requestRuntimePermissions()
        try { JblNotifications.ensureChannels(this) } catch (_: Exception) {}

        val btManager = getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
        router = ApiRouter(
            context = this,
            adapter = btManager?.adapter,
            pushNamedEvent = { eventName, eventJson ->
                val nameQuoted = JSONObject.quote(eventName)
                val jsonQuoted = JSONObject.quote(eventJson)
                mainHandler.post {
                    if (::webView.isInitialized) {
                        webView.evaluateJavascript("window.__jblPushEvent && window.__jblPushEvent($nameQuoted, $jsonQuoted);", null)
                    }
                }
            },
            pushAudioFrame = { frameJson ->
                val jsonQuoted = JSONObject.quote(frameJson)
                mainHandler.post {
                    if (::webView.isInitialized) {
                        webView.evaluateJavascript("window.__jblPushAudio && window.__jblPushAudio($jsonQuoted);", null)
                    }
                }
            }
        )

        rootContainer = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#12100E"))
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        }

        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { _, windowInsets ->
            val insets = windowInsets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val d = resources.displayMetrics.density.coerceAtLeast(1f)
            safeTopPx = insets.top / d
            safeBottomPx = insets.bottom / d
            safeLeftPx = insets.left / d
            safeRightPx = insets.right / d
            pushSafeAreaVars()
            windowInsets
        }

        if (BuildConfig.DEBUG) {
            try { WebView.setWebContentsDebuggingEnabled(true) } catch (_: Throwable) {}
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (::webView.isInitialized && webView.canGoBack()) {
                    webView.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })

        setContentView(rootContainer)
        ViewCompat.requestApplyInsets(rootContainer)
        registerBtReceiver()
        initWebView()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun initWebView() {
        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

        val created: WebView = try {
            WebView(this).apply {
                setBackgroundColor(Color.parseColor("#12100E"))
                overScrollMode = WebView.OVER_SCROLL_NEVER
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.cacheMode = WebSettings.LOAD_NO_CACHE
                settings.useWideViewPort = true
                settings.loadWithOverviewMode = true
                settings.mediaPlaybackRequiresUserGesture = false
                addJavascriptInterface(JsBridge(), "JblAndroidBridge")
            }
        } catch (err: Throwable) {
            showNativeFallback("Android WebView could not start (${err.javaClass.simpleName}). Update Android System WebView and retry.")
            return
        }

        webView = created

        if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            try {
                WebViewCompat.addDocumentStartJavaScript(
                    webView,
                    FETCH_AND_SSE_SHIM,
                    setOf("https://appassets.androidplatform.net")
                )
            } catch (_: Throwable) {}
        }

        webView.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                return assetLoader.shouldInterceptRequest(request.url)
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                if (uri.host != "appassets.androidplatform.net" && (uri.scheme == "http" || uri.scheme == "https")) {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, uri))
                    } catch (_: Exception) {
                    }
                    return true
                }
                return false
            }

            override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
                super.onPageStarted(view, url, favicon)
                view.evaluateJavascript(FETCH_AND_SSE_SHIM, null)
                pushSafeAreaVars()
            }

            override fun onPageFinished(view: WebView, url: String?) {
                super.onPageFinished(view, url)
                pushSafeAreaVars()
            }

            override fun onReceivedError(
                view: WebView,
                request: WebResourceRequest,
                error: WebResourceError
            ) {
                super.onReceivedError(view, request, error)
                if (request.isForMainFrame) {
                    showNativeFallback("Could not load UI (${error.description}).")
                }
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                if (::rootContainer.isInitialized) {
                    rootContainer.removeView(view)
                }
                try { view.destroy() } catch (_: Throwable) {}
                mainHandler.post { initWebView() }
                return true
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView,
                filePathCallback: ValueCallback<Array<Uri>>,
                fileChooserParams: FileChooserParams
            ): Boolean {
                fileUploadCallback?.onReceiveValue(null)
                fileUploadCallback = filePathCallback
                return try {
                    fileChooserLauncher.launch(arrayOf("application/json", "text/plain", "*/*"))
                    true
                } catch (_: Exception) {
                    fileUploadCallback = null
                    false
                }
            }
        }

        rootContainer.removeAllViews()
        rootContainer.addView(
            webView,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        )
        webView.loadUrl("https://appassets.androidplatform.net/assets/web/index.html")
    }

    private fun showNativeFallback(message: String) {
        if (!::rootContainer.isInitialized) return
        rootContainer.removeAllViews()
        rootContainer.setBackgroundColor(Color.parseColor("#12100E"))
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(64, 64, 64, 64)
        }
        val title = TextView(this).apply {
            text = "Tune 770NC Control Center"
            setTextColor(Color.parseColor("#FAF8F5"))
            textSize = 20f
            gravity = Gravity.CENTER
        }
        val body = TextView(this).apply {
            text = message
            setTextColor(Color.parseColor("#B8B2AA"))
            textSize = 14f
            gravity = Gravity.CENTER
            setPadding(0, 24, 0, 36)
        }
        val retry = Button(this).apply {
            text = "Retry"
            setTextColor(Color.WHITE)
            setBackgroundColor(Color.parseColor("#FF4F00"))
            setOnClickListener { initWebView() }
        }
        box.addView(title)
        box.addView(body)
        box.addView(retry)
        rootContainer.addView(
            box,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
        )
    }

    private fun pushSafeAreaVars() {
        val js = "document.documentElement&&(function(s){" +
            "s.setProperty('--jbl-sat','${"%.2f".format(java.util.Locale.US, safeTopPx)}px');" +
            "s.setProperty('--jbl-sab','${"%.2f".format(java.util.Locale.US, safeBottomPx)}px');" +
            "s.setProperty('--jbl-sal','${"%.2f".format(java.util.Locale.US, safeLeftPx)}px');" +
            "s.setProperty('--jbl-sar','${"%.2f".format(java.util.Locale.US, safeRightPx)}px');" +
            "})(document.documentElement.style);"
        mainHandler.post {
            if (::webView.isInitialized) {
                webView.evaluateJavascript(js, null)
            }
        }
    }

    private fun registerBtReceiver() {
        if (btReceiverRegistered) return
        val filter = IntentFilter().apply {
            addAction(BluetoothDevice.ACTION_ACL_CONNECTED)
            addAction(BluetoothA2dp.ACTION_CONNECTION_STATE_CHANGED)
            addAction(BluetoothHeadset.ACTION_CONNECTION_STATE_CHANGED)
        }
        try {
            ContextCompat.registerReceiver(this, btStateReceiver, filter, ContextCompat.RECEIVER_EXPORTED)
            btReceiverRegistered = true
        } catch (_: Exception) {
            btReceiverRegistered = false
        }
    }

    @Suppress("DEPRECATION")
    private fun configureSystemBars() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.TRANSPARENT
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
    }

    override fun onResume() {
        super.onResume()
        mainHandler.removeCallbacks(releaseRunnable)
        router.onForeground()
        if (::webView.isInitialized) {
            webView.onResume()
            webView.evaluateJavascript("window.__jblOnResume && window.__jblOnResume();", null)
        }
    }

    override fun onPause() {
        if (::webView.isInitialized) {
            webView.onPause()
        }
        router.onBackground()
        super.onPause()
        mainHandler.postDelayed(releaseRunnable, 2500L)
    }

    override fun onDestroy() {
        mainHandler.removeCallbacks(releaseRunnable)
        if (btReceiverRegistered) {
            try { unregisterReceiver(btStateReceiver) } catch (_: Exception) {}
            btReceiverRegistered = false
        }
        router.shutdown()
        scope.cancel()
        if (::webView.isInitialized) webView.destroy()
        super.onDestroy()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 770 && grantResults.any { it == PackageManager.PERMISSION_GRANTED }) {
            router.onPermissionsGranted()
            if (!hadBtPermissionAtLaunch && hasBluetoothPermission() && ::webView.isInitialized) {
                hadBtPermissionAtLaunch = true
                webView.evaluateJavascript("window.__jblOnResume && window.__jblOnResume();", null)
            }
        }
    }

    private fun hasBluetoothPermission(): Boolean {
        return Build.VERSION.SDK_INT < Build.VERSION_CODES.S ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED
    }

    private fun requestRuntimePermissions() {
        val needed = ArrayList<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.BLUETOOTH_CONNECT)
            }
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_SCAN) != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.BLUETOOTH_SCAN)
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        if (needed.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, needed.toTypedArray(), 770)
        }
    }

    inner class JsBridge {
        @JavascriptInterface
        fun request(reqId: String, method: String, path: String, body: String?) {
            scope.launch {
                val (status, json) = router.handle(method, path, body)
                val quoted = JSONObject.quote(json)
                val idQuoted = JSONObject.quote(reqId)
                mainHandler.post {
                    if (::webView.isInitialized) {
                        webView.evaluateJavascript("window.__jblResolve && window.__jblResolve($idQuoted, $status, $quoted);", null)
                    }
                }
            }
        }

        @JavascriptInterface
        fun subscribeEvents() {
            router.subscribeEvents()
        }

        @JavascriptInterface
        fun unsubscribeEvents() {
            router.unsubscribeEvents()
        }

        @JavascriptInterface
        fun subscribeAudioStream() {
            router.subscribeAudioStream()
        }

        @JavascriptInterface
        fun unsubscribeAudioStream() {
            router.unsubscribeAudioStream()
        }

        @JavascriptInterface
        fun saveBackup(filename: String, jsonText: String) {
            mainHandler.post {
                pendingExportJson = jsonText
                try {
                    exportBackupLauncher.launch(filename.ifBlank { "jbl-settings.json" })
                } catch (_: Exception) {
                    pendingExportJson = null
                }
            }
        }

        @JavascriptInterface
        fun setSystemBarTheme(lightSurface: Boolean) {
            mainHandler.post {
                WindowInsetsControllerCompat(window, window.decorView).apply {
                    isAppearanceLightStatusBars = lightSurface
                    isAppearanceLightNavigationBars = lightSurface
                }
                val bg = Color.parseColor(if (lightSurface) "#ECE9E4" else "#12100E")
                if (::rootContainer.isInitialized) rootContainer.setBackgroundColor(bg)
                if (::webView.isInitialized) webView.setBackgroundColor(bg)
            }
        }
    }

    companion object {
        private const val FETCH_AND_SSE_SHIM = """
            (function() {
              if (window.__jblBridgeInstalled) return;
              window.__jblBridgeInstalled = true;
              window.__jblAndroid = true;

              function syncBarContrast() {
                try {
                  const de = document.documentElement;
                  if (!de) return;
                  if (!de.classList.contains('is-android')) de.classList.add('is-android');
                  const curtain = document.getElementById('splash-curtain');
                  const splashOn = curtain && !curtain.hidden;
                  const darkScreen = de.classList.contains('is-disconnected-view');
                  window.JblAndroidBridge && window.JblAndroidBridge.setSystemBarTheme(!splashOn && !darkScreen);
                } catch (_) {}
              }
              try {
                const mo = new MutationObserver(syncBarContrast);
                if (document.documentElement) {
                  document.documentElement.classList.add('is-android');
                  mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
                }
                document.addEventListener('DOMContentLoaded', () => {
                  if (document.documentElement) {
                    document.documentElement.classList.add('is-android');
                    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
                  }
                  const curtain = document.getElementById('splash-curtain');
                  if (curtain) mo.observe(curtain, { attributes: true, attributeFilter: ['hidden'] });
                  syncBarContrast();
                });
              } catch (_) {}

              const pending = new Map();
              let seq = 0;

              window.__jblResolve = function(id, status, bodyText) {
                const entry = pending.get(id);
                if (!entry) return;
                pending.delete(id);
                entry.resolve(new Response(bodyText, {
                  status: status,
                  headers: { 'Content-Type': 'application/json; charset=utf-8' }
                }));
              };

              const origFetch = window.fetch.bind(window);
              window.fetch = function(input, init) {
                const url = typeof input === 'string' ? input : (input && input.url ? input.url : '');
                if (url.startsWith('/api/')) {
                  const id = 'r' + (++seq);
                  const method = (init && init.method)
                    ? String(init.method).toUpperCase()
                    : (input && typeof input === 'object' && input.method ? String(input.method).toUpperCase() : 'GET');
                  const body = (init && typeof init.body === 'string') ? init.body : '';
                  return new Promise((resolve) => {
                    pending.set(id, { resolve });
                    window.JblAndroidBridge.request(id, method, url, body);
                  });
                }
                return origFetch(input, init);
              };

              const eventSources = new Set();
              const audioSources = new Set();

              window.__jblPushEvent = function(eventName, jsonText) {
                for (const es of eventSources) {
                  try {
                    const ev = new MessageEvent(eventName, { data: jsonText });
                    if (eventName === 'message' && typeof es.onmessage === 'function') es.onmessage(ev);
                    es._dispatch(eventName, ev);
                  } catch (_) {}
                }
              };

              window.__jblPushAudio = function(jsonText) {
                for (const es of audioSources) {
                  try {
                    const ev = new MessageEvent('message', { data: jsonText });
                    if (typeof es.onmessage === 'function') es.onmessage(ev);
                    es._dispatch('message', ev);
                  } catch (_) {}
                }
              };

              const OrigEventSource = window.EventSource;
              window.EventSource = function(url) {
                if (typeof url === 'string' && url.startsWith('/api/')) {
                  const map = new Map();
                  const isAudio = url === '/api/audio-stream';
                  const isEvents = url === '/api/events';
                  const fake = {
                    url,
                    readyState: 1,
                    onmessage: null,
                    onerror: null,
                    onopen: null,
                    addEventListener(t, fn) {
                      if (!map.has(t)) map.set(t, new Set());
                      map.get(t).add(fn);
                    },
                    removeEventListener(t, fn) {
                      map.get(t) && map.get(t).delete(fn);
                    },
                    _dispatch(t, ev) {
                      const s = map.get(t);
                      if (s) s.forEach((fn) => { try { fn(ev); } catch (_) {} });
                    },
                    close() {
                      fake.readyState = 2;
                      if (isEvents) {
                        eventSources.delete(fake);
                        if (eventSources.size === 0) window.JblAndroidBridge.unsubscribeEvents();
                      } else if (isAudio) {
                        audioSources.delete(fake);
                        if (audioSources.size === 0) window.JblAndroidBridge.unsubscribeAudioStream();
                      }
                    }
                  };
                  if (isEvents) {
                    eventSources.add(fake);
                    setTimeout(() => {
                      if (fake.readyState !== 2) {
                        if (typeof fake.onopen === 'function') fake.onopen(new Event('open'));
                        fake._dispatch('open', new Event('open'));
                        window.JblAndroidBridge.subscribeEvents();
                      }
                    }, 0);
                  } else if (isAudio) {
                    audioSources.add(fake);
                    setTimeout(() => {
                      if (fake.readyState !== 2) {
                        if (typeof fake.onopen === 'function') fake.onopen(new Event('open'));
                        fake._dispatch('open', new Event('open'));
                        window.JblAndroidBridge.subscribeAudioStream();
                      }
                    }, 0);
                  }
                  return fake;
                }
                return new OrigEventSource(url);
              };

              // Support <a download="jbl-settings.json" href="blob:..."> export inside Android WebView
              const blobRegistry = new Map();
              if (window.URL && typeof URL.createObjectURL === 'function') {
                const origCreate = URL.createObjectURL.bind(URL);
                const origRevoke = URL.revokeObjectURL.bind(URL);
                URL.createObjectURL = function(obj) {
                  const u = origCreate(obj);
                  if (obj && typeof obj.text === 'function') blobRegistry.set(u, obj);
                  return u;
                };
                URL.revokeObjectURL = function(u) {
                  setTimeout(() => blobRegistry.delete(u), 5000);
                  return origRevoke(u);
                };
                document.addEventListener('click', (e) => {
                  const a = e.target && e.target.closest ? e.target.closest('a[download]') : null;
                  if (!a) return;
                  const href = a.getAttribute('href') || '';
                  if (href.startsWith('blob:') && blobRegistry.has(href)) {
                    e.preventDefault();
                    const blob = blobRegistry.get(href);
                    blob.text().then((txt) => {
                      window.JblAndroidBridge.saveBackup(a.getAttribute('download') || 'jbl-settings.json', txt);
                    }).catch(() => {});
                  }
                }, true);
              }
            })();
        """
    }
}
