package ai.jarvis.mobile

import ai.jarvis.mobile.core.network.CallInvite
import ai.jarvis.mobile.ui.JarvisRoot
import ai.jarvis.mobile.ui.theme.JarvisTheme
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import java.net.URLDecoder

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handleInvite(intent)
        val app = application as JarvisApp
        setContent {
            JarvisTheme {
                JarvisRoot(app)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleInvite(intent)
    }

    private fun handleInvite(intent: Intent) {
        val uri = intent.data ?: return
        if (!uri.scheme.equals("jarvis", ignoreCase = true)) return
        if (!uri.host.equals("call", ignoreCase = true)) return

        val token = fragmentValue(uri.fragment, "token")
        if (token.isBlank()) return
        val app = application as JarvisApp
        app.container.speech.stop()
        app.container.acceptInvite(
            CallInvite(
                url = uri.toString(),
                token = token,
                identity = uri.getQueryParameter("identity").orEmpty(),
                callId = uri.lastPathSegment.orEmpty(),
                roomName = uri.getQueryParameter("room").orEmpty(),
                livekitUrl = uri.getQueryParameter("url").orEmpty(),
                contactName = uri.getQueryParameter("name").orEmpty(),
                subject = uri.getQueryParameter("subject").orEmpty(),
                record = uri.getQueryParameter("record") == "1",
            )
        )
    }

    private fun fragmentValue(fragment: String?, key: String): String {
        if (fragment.isNullOrBlank()) return ""
        for (part in fragment.split("&")) {
            val index = part.indexOf('=')
            if (index <= 0) continue
            if (part.substring(0, index) == key) {
                return runCatching { URLDecoder.decode(part.substring(index + 1), "UTF-8") }
                    .getOrDefault(part.substring(index + 1))
            }
        }
        return ""
    }
}
