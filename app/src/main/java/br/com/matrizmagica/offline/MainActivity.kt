package br.com.matrizmagica.offline

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.util.Base64
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.FileProvider
import java.io.File

class MainActivity : ComponentActivity() {
    private val siteUrl = "https://matriz-magica-vs-rm.onrender.com/"
    private val siteHost = "matriz-magica-vs-rm.onrender.com"
    private lateinit var webView: WebView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPesBase64: String? = null

    private val pickImage = registerForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        val callback = filePathCallback
        filePathCallback = null
        callback?.onReceiveValue(uri?.let { arrayOf(it) })
    }

    private val savePes = registerForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        val base64Data = pendingPesBase64
        pendingPesBase64 = null
        if (uri != null && base64Data != null) savePesTo(uri, base64Data)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        webView = WebView(this)
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mediaPlaybackRequiresUserGesture = false
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                return handleUrl(request.url)
            }

            @Deprecated("Deprecated in Java")
            override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean {
                return handleUrl(Uri.parse(url))
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                filePathCallback?.onReceiveValue(null)
                filePathCallback = callback
                pickImage.launch("image/*")
                return true
            }

            override fun onCreateWindow(
                view: WebView,
                isDialog: Boolean,
                isUserGesture: Boolean,
                resultMsg: android.os.Message
            ): Boolean {
                val popup = WebView(this@MainActivity)
                popup.webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                        openExternal(request.url)
                        return true
                    }

                    @Deprecated("Deprecated in Java")
                    override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean {
                        openExternal(Uri.parse(url))
                        return true
                    }
                }
                val transport = resultMsg.obj as WebView.WebViewTransport
                transport.webView = popup
                resultMsg.sendToTarget()
                return true
            }
        }
        webView.addJavascriptInterface(AndroidBridge(), "AndroidBridge")
        webView.loadUrl(siteUrl)
        setContentView(webView)
    }

    private fun handleUrl(uri: Uri): Boolean {
        if (uri.scheme == "http" || uri.scheme == "https") {
            if (uri.host == siteHost) return false
            openExternal(uri)
            return true
        }
        openExternal(uri)
        return true
    }

    private fun openExternal(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: ActivityNotFoundException) {
            // No external app is available for this link.
        }
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun downloadPes(base64Data: String) {
            pendingPesBase64 = base64Data
            savePes.launch("matriz-magica.pes")
        }

        @JavascriptInterface
        fun downloadImage(base64Data: String) {
            shareFile(base64Data, "imagem-matriz-magica-ia.png", "image/png")
        }

        private fun shareFile(base64Data: String, name: String, mimeType: String) {
            runOnUiThread {
                try {
                    val file = File(cacheDir, name)
                    file.writeBytes(Base64.decode(base64Data, Base64.DEFAULT))
                    val uri = FileProvider.getUriForFile(
                        this@MainActivity,
                        "${packageName}.fileprovider",
                        file
                    )
                    val intent = Intent(Intent.ACTION_SEND).apply {
                        type = mimeType
                        putExtra(Intent.EXTRA_STREAM, uri)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    startActivity(Intent.createChooser(intent, "Salvar ou compartilhar"))
                } catch (_: Exception) {
                    // The WebView remains usable if Android cannot open the share sheet.
                }
            }

        }
    }

    private fun savePesTo(uri: Uri, base64Data: String) {
        runOnUiThread {
            try {
                contentResolver.openOutputStream(uri)?.use { output ->
                    output.write(Base64.decode(base64Data, Base64.DEFAULT))
                }
            } catch (_: Exception) {
                // The Android file chooser already selected the destination.
            }
        }
    }

    override fun onBackPressed() {
        if (webView.canGoBack()) webView.goBack() else super.onBackPressed()
    }
}
