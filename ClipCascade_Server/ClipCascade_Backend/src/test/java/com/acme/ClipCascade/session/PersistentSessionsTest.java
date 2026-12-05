package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.socket.CloseStatus;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;

/**
 * Sessions kept in the database (CC_SESSION_PERSISTENCE_ENABLED=true): their
 * timeout before and after login, and how open WebSockets follow a login that
 * changes or ends. Expiry itself is covered by PersistentSessionExpiryTest.
 *
 * The timeouts here are minutes long on purpose. A stored session takes its
 * last access time from the start of a request, so a login that takes longer
 * than a short timeout (seconds, on a loaded machine) stores a session that has
 * already expired, and the test then fails for a reason it is not about.
 * Sockets are checked every 300 ms.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:sessions_persistent;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_SESSION_PERSISTENCE_ENABLED=true",
                "CC_SESSION_TIMEOUT=10m",
                "CC_ANONYMOUS_SESSION_TIMEOUT=5m",
                "app.websocket.session-check-interval-ms=300",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class PersistentSessionsTest {

    private static final String SOCKET = "/clipsocket";

    @LocalServerPort
    private int port;

    @Autowired
    private JdbcTemplate jdbc;

    private List<Integer> timeoutOf(String sessionId) {
        return jdbc.queryForList(
                "SELECT MAX_INACTIVE_INTERVAL FROM SPRING_SESSION WHERE SESSION_ID = ?", Integer.class, sessionId);
    }

    private boolean stored(String sessionId) {
        return !timeoutOf(sessionId).isEmpty();
    }

    @Test
    void sessionStartsShortAndGetsTheConfiguredTimeoutAtLogin() throws Exception {
        LoginClient client = new LoginClient(port);

        client.openLoginPage();
        String anonymousId = client.sessionId();
        assertEquals(List.of(300), timeoutOf(anonymousId));

        client.login();
        assertNotEquals(anonymousId, client.sessionId());
        assertEquals(List.of(600), timeoutOf(client.sessionId()));
        assertFalse(stored(anonymousId));
    }

    @Test
    void socketIsClosedWhenItsLoginEnds() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(600);
        assertTrue(socket.isOpen());

        // The session ends without any of the explicit logout or revoke paths.
        jdbc.update("DELETE FROM SPRING_SESSION WHERE SESSION_ID = ?", client.sessionId());

        CloseStatus status = socket.awaitClose(5);
        assertEquals(1008, status.getCode());
    }

    @Test
    void loggingInAgainOnTheSameSessionKeepsItsSocket() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        String firstId = client.sessionId();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        client.login();
        assertNotEquals(firstId, client.sessionId());
        Thread.sleep(1500);
        assertTrue(socket.isOpen(), "the socket was closed although its login continued");

        client.logout();
        assertEquals(1008, socket.awaitClose(5).getCode());
    }
}
