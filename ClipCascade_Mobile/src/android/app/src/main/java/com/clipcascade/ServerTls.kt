package com.clipcascade

import android.content.Context
import android.security.KeyChain
import com.facebook.react.modules.network.CustomClientBuilder
import com.facebook.react.modules.network.NetworkingModule
import com.facebook.react.modules.websocket.WebSocketModule
import java.net.InetAddress
import java.net.Socket
import java.security.KeyStore
import java.security.Principal
import java.security.PrivateKey
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocketFactory
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509KeyManager
import javax.net.ssl.X509TrustManager
import okhttp3.ConnectionPool
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Protocol

/** One immutable TLS configuration shared by fetch and both WebSocket modes. */
internal object ServerTls {
    private data class Configuration(
        val serverUrl: String,
        val pem: String,
        val clientAlias: String,
        val factory: SSLSocketFactory,
        val trustManager: X509TrustManager,
        val pool: ConnectionPool = ConnectionPool(),
    )

    @Volatile private var configuration: Configuration? = null

    fun install() {
        val customize = CustomClientBuilder { builder -> applyTo(builder) }
        NetworkingModule.setCustomClientBuilder(customize)
        WebSocketModule.setCustomClientBuilder(customize)
    }

    internal fun applyTo(builder: OkHttpClient.Builder) {
        configuration?.let {
            builder.sslSocketFactory(it.factory, it.trustManager).connectionPool(it.pool)
                // HTTP/2 can reuse one TLS connection for multiple hostnames. Force
                // a separate handshake per host to enforce the server-only scope.
                .protocols(listOf(Protocol.HTTP_1_1))
        }
    }

    fun certificates(bytes: ByteArray): List<X509Certificate> {
        require(bytes.isNotEmpty() && bytes.size <= 1024 * 1024) {
            "CA bundle must be between 1 byte and 1 MiB."
        }
        val certs = CertificateFactory.getInstance("X.509")
            .generateCertificates(bytes.inputStream()).map { it as X509Certificate }
        require(certs.isNotEmpty()) { "No X.509 certificates found in the CA bundle." }
        return certs
    }

    /**
     * [pem] adds trusted CAs and [clientAlias] names a KeyChain client certificate,
     * both for the configured server host only. Blank values keep system defaults.
     * KeyChain blocks, so call this off the main thread.
     */
    @Synchronized fun configure(appContext: Context, serverUrl: String, pem: String, clientAlias: String = "") {
        if (pem.isBlank() && clientAlias.isBlank()) {
            configuration?.pool?.evictAll()
            configuration = null
            return
        }
        if (configuration?.let {
                it.serverUrl == serverUrl && it.pem == pem && it.clientAlias == clientAlias
            } == true) return
        val url = requireNotNull(serverUrl.toHttpUrlOrNull()) { "Invalid server URL." }
        // HTTP/WS do not use TLS; keep the bundle available for HTTPS/WSS.
        val system = trustManager(null)
        val trust = if (pem.isBlank()) system else customTrust(system, pem)
        val keys = if (clientAlias.isBlank()) null else clientKeyManager(appContext, clientAlias)
        val systemFactory = context(system).socketFactory
        val serverFactory = context(trust, keys).socketFactory
        val next = Configuration(serverUrl, pem, clientAlias,
            HostSocketFactory(url.host, systemFactory, serverFactory), trust)
        configuration?.pool?.evictAll()
        configuration = next
    }

    private fun customTrust(system: X509TrustManager, pem: String): X509TrustManager {
        val store = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null) }
        certificates(pem.toByteArray(Charsets.UTF_8)).forEachIndexed { index, cert ->
            store.setCertificateEntry("ca-$index", cert)
        }
        val custom = trustManager(store)
        return object : X509TrustManager {
            override fun getAcceptedIssuers(): Array<X509Certificate> =
                system.acceptedIssuers + custom.acceptedIssuers
            override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) =
                system.checkClientTrusted(chain, authType)
            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
                try {
                    system.checkServerTrusted(chain, authType)
                } catch (e: CertificateException) {
                    custom.checkServerTrusted(chain, authType)
                }
            }
        }
    }

    // Load the KeyChain entry once; the user granted this app access to it in the
    // system picker. A removed certificate fails here instead of mid-handshake.
    private fun clientKeyManager(appContext: Context, alias: String): X509KeyManager {
        val key = KeyChain.getPrivateKey(appContext, alias)
        val chain = KeyChain.getCertificateChain(appContext, alias)
        require(key != null && !chain.isNullOrEmpty()) {
            "Client certificate \"$alias\" is unavailable. Choose it again."
        }
        return ClientKeyManager(alias, key, chain)
    }

    private fun trustManager(store: KeyStore?): X509TrustManager =
        TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply {
            init(store)
        }.trustManagers.filterIsInstance<X509TrustManager>().single()

    private fun context(manager: X509TrustManager, keys: X509KeyManager? = null): SSLContext =
        SSLContext.getInstance("TLS").apply {
            init(keys?.let { arrayOf(it) }, arrayOf(manager), SecureRandom())
        }

    // Always offer the selected certificate; the server decides whether it accepts it.
    private class ClientKeyManager(
        private val alias: String,
        private val key: PrivateKey,
        private val chain: Array<X509Certificate>,
    ) : X509KeyManager {
        override fun chooseClientAlias(keyType: Array<String>?, issuers: Array<Principal>?, socket: Socket?) = alias
        override fun getClientAliases(keyType: String?, issuers: Array<Principal>?) = arrayOf(alias)
        override fun getCertificateChain(alias: String?) = if (alias == this.alias) chain.clone() else null
        override fun getPrivateKey(alias: String?) = if (alias == this.alias) key else null
        override fun chooseServerAlias(keyType: String?, issuers: Array<Principal>?, socket: Socket?): String? = null
        override fun getServerAliases(keyType: String?, issuers: Array<Principal>?): Array<String>? = null
    }

    // OkHttp supplies the URL hostname when layering TLS over its connected socket.
    // Select the TLS context here so redirects and unrelated hosts cannot use the
    // imported CA or receive the client certificate. Keep OkHttp's default
    // hostname verifier unchanged.
    private class HostSocketFactory(
        private val host: String,
        private val system: SSLSocketFactory,
        private val server: SSLSocketFactory,
    ) : SSLSocketFactory() {
        private fun factory(name: String) =
            if (name.removePrefix("[").removeSuffix("]").equals(host, ignoreCase = true)) server else system
        override fun getDefaultCipherSuites(): Array<String> = system.defaultCipherSuites
        override fun getSupportedCipherSuites(): Array<String> = system.supportedCipherSuites
        override fun createSocket(): Socket = system.createSocket()
        override fun createSocket(s: Socket, host: String, port: Int, autoClose: Boolean): Socket =
            factory(host).createSocket(s, host, port, autoClose)
        override fun createSocket(host: String, port: Int): Socket = factory(host).createSocket(host, port)
        override fun createSocket(host: String, port: Int, local: InetAddress, localPort: Int): Socket =
            factory(host).createSocket(host, port, local, localPort)
        override fun createSocket(address: InetAddress, port: Int): Socket = system.createSocket(address, port)
        override fun createSocket(address: InetAddress, port: Int, local: InetAddress, localPort: Int): Socket =
            system.createSocket(address, port, local, localPort)
    }
}
