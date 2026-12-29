package app.jarvis.ultimate

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.text.InputType
import android.text.method.ScrollingMovementMethod
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

/** Small native companion UI: pairing, chat/status, stop and offline flush. */
class MainActivity : AppCompatActivity() {
    private var client: DeviceClient? = null
    private lateinit var statusView: TextView
    private lateinit var logView: TextView
    private lateinit var pairingInput: EditText
    private lateinit var chatInput: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(20))
            setBackgroundColor(Color.rgb(16, 25, 29))
        }
        root.addView(textView("JARVIS Ultimate", 26, Color.rgb(241, 239, 230)))
        statusView = textView("Not paired", 15, Color.rgb(130, 214, 190))
        root.addView(statusView)

        pairingInput = EditText(this).apply {
            hint = "jarvis://pair?… (PC pairing payload)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS or InputType.TYPE_TEXT_VARIATION_URI
            setTextColor(Color.WHITE)
            setHintTextColor(Color.GRAY)
        }
        root.addView(pairingInput)
        root.addView(button("Open pairing / register") { openPairing(pairingInput.text.toString()) })
        root.addView(button("Register this device") { register() })

        chatInput = EditText(this).apply {
            hint = "Message to the PC assistant"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            setTextColor(Color.WHITE)
            setHintTextColor(Color.GRAY)
        }
        root.addView(chatInput)
        root.addView(button("Send encrypted chat") { send() })
        root.addView(button("Read PC status") { status() })
        root.addView(button("Flush offline queue") { flush() })
        root.addView(button("Stop PC Pilot") { stopPilot() })

        logView = textView("", 14, Color.LTGRAY).apply {
            movementMethod = ScrollingMovementMethod()
            minLines = 5
            maxLines = 12
        }
        val logScroll = ScrollView(this)
        logScroll.addView(logView, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        root.addView(logScroll)
        root.addView(textView("Android sends commands only. Screen/camera control stays on the PC.", 13, Color.GRAY))
        setContentView(root)

        client = try {
            DeviceClient.fromSaved(this)
        } catch (error: Exception) {
            show("Secure storage unavailable: ${error.message}")
            null
        }
        client?.let { statusView.text = "Paired device: ${it.deviceId}" }
        handlePairing(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handlePairing(intent)
    }

    private fun handlePairing(intent: Intent) {
        val data = intent.data ?: return
        if (data.scheme != "jarvis" || data.host != "pair") return
        openPairing(data.toString())
    }

    private fun openPairing(payload: String) {
        if (payload.isBlank()) {
            show("Paste the pairing payload or open the JARVIS QR link")
            return
        }
        try {
            val paired = DeviceClient.fromPairing(payload, this)
            client?.close()
            client = paired
            statusView.text = "Pairing saved for ${client?.deviceId}; register when ready"
            register()
        } catch (error: Exception) {
            show("Invalid pairing payload: ${error.message}")
        }
    }

    private fun register() {
        val current = client ?: run {
            show("Open a pairing payload first")
            return
        }
        current.register { result -> showResult(result, "Registered") }
    }

    private fun send() {
        val current = client ?: run {
            show("Pair a PC first")
            return
        }
        val message = chatInput.text.toString().trim()
        if (message.isEmpty()) return
        current.sendCommand(message) { result ->
            showResult(result, "Command accepted")
            if (result.isSuccess) chatInput.setText("")
        }
    }

    private fun status() {
        client?.status { result -> showResult(result, "PC status") } ?: show("Pair a PC first")
    }

    private fun flush() {
        client?.flush { result -> showResult(result, "Queue flushed") } ?: show("Pair a PC first")
    }

    private fun stopPilot() {
        client?.stop { result -> showResult(result, "Stop requested") } ?: show("Pair a PC first")
    }

    private fun showResult(result: Result<String>, prefix: String) {
        val message = result.getOrNull() ?: result.exceptionOrNull()?.message ?: "Unknown error"
        show("$prefix: $message")
    }

    private fun show(message: String) {
        statusView.text = message
        logView.append("\n$message")
    }

    private fun textView(value: String, size: Int, color: Int) = TextView(this).apply {
        text = value
        textSize = size.toFloat()
        setTextColor(color)
        setPadding(0, dp(7), 0, dp(7))
    }

    private fun button(label: String, action: () -> Unit) = Button(this).apply {
        text = label
        setOnClickListener { action() }
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    override fun onDestroy() {
        client?.close()
        super.onDestroy()
    }
}
