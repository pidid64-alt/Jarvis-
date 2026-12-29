package app.jarvis.ultimate

import java.security.MessageDigest
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/** Wire-compatible with jarvis.devices.security (HKDF-SHA256 + AES-GCM). */
object DeviceCrypto {
    const val AAD = "jarvis-device-v1"
    private const val INFO = "jarvis-device-sync-v1"

    private fun sha256(value: ByteArray): ByteArray =
        MessageDigest.getInstance("SHA-256").digest(value)

    private fun hmac(key: ByteArray, value: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(value)
    }

    fun deriveKey(token: String, deviceId: String): SecretKeySpec {
        require(token.isNotEmpty() && deviceId.isNotEmpty())
        val salt = sha256(deviceId.toByteArray(Charsets.UTF_8))
        val prk = hmac(salt, token.toByteArray(Charsets.UTF_8))
        val info = INFO.toByteArray(Charsets.UTF_8) + byteArrayOf(1)
        return SecretKeySpec(hmac(prk, info), "AES")
    }

    fun encrypt(plaintext: String, token: String, deviceId: String): String {
        val nonce = ByteArray(12).also { java.security.SecureRandom().nextBytes(it) }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, deriveKey(token, deviceId), GCMParameterSpec(128, nonce))
        cipher.updateAAD(AAD.toByteArray(Charsets.UTF_8))
        val encrypted = cipher.doFinal(plaintext.toByteArray(Charsets.UTF_8))
        return Base64.getEncoder().encodeToString(nonce + encrypted)
    }

    fun decrypt(payload: String, token: String, deviceId: String): String {
        val raw = Base64.getDecoder().decode(payload)
        require(raw.size >= 28) { "encrypted payload is too short" }
        val nonce = raw.copyOfRange(0, 12)
        val ciphertext = raw.copyOfRange(12, raw.size)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, deriveKey(token, deviceId), GCMParameterSpec(128, nonce))
        cipher.updateAAD(AAD.toByteArray(Charsets.UTF_8))
        return String(cipher.doFinal(ciphertext), Charsets.UTF_8)
    }
}
