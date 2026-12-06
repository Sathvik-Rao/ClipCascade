package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.security.core.session.SessionRegistry;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;

/**
 * The P2P signaling socket follows its login the same way the clipboard relay
 * socket does: kept alive while open, closed when the login ends.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:sessions_p2p;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_P2P_ENABLED=true",
                "CC_SESSION_TIMEOUT=3s",
                "app.websocket.session-check-interval-ms=300",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class P2PSignalingSessionsTest {

    @LocalServerPort
    private int port;

    @Autowired
    private SessionRegistry sessionRegistry;

    @Test
    void signalingSocketIsKeptAliveAndClosedWithItsLogin() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket("/p2psignaling");

        Thread.sleep(5000);
        assertTrue(socket.isOpen(), "a connected client was dropped for being idle");
        assertTrue(client.isLoggedIn(), "the login expired under an open socket");

        // Revoked in the registry only, as an expired or replaced login would be.
        sessionRegistry.getSessionInformation(client.sessionId()).expireNow();

        assertEquals(1008, socket.awaitClose(5).getCode());
    }
}
