package app.jarvis.ultimate

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/** App-private encrypted storage for pairing material and offline payloads. */
class SecureStore(context: Context) {
    private val preferences = EncryptedSharedPreferences.create(
        context.applicationContext,
        "jarvis-ultimate-secure",
        MasterKey.Builder(context.applicationContext)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    fun get(key: String): String? = preferences.getString(key, null)

    fun put(key: String, value: String) {
        check(preferences.edit().putString(key, value).commit()) {
            "Could not persist secure preference"
        }
    }

    fun remove(key: String) {
        check(preferences.edit().remove(key).commit()) {
            "Could not update secure preference"
        }
    }
}
