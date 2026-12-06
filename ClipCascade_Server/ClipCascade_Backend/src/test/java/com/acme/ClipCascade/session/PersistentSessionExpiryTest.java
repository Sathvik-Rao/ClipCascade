package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.function.BooleanSupplier;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;

/**
 * Expiry of sessions kept in the database (CC_SESSION_PERSISTENCE_ENABLED=true):
 * removal of expired rows, and how an open socket holds off its login's idle
 * timeout without changing it.
 *
 * The idle timeout is 15 seconds (10 before login), sockets are checked every
 * 300 ms and expired rows are removed every second, so that each can be
 * observed. A stored session takes its last access time from the start of a
 * request, so a login slower than these timeouts would store a session that
 * has already expired; they are kept well above the slowest login seen on a
 * busy machine (about three seconds).
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:sessions_expiry;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_SESSION_PERSISTENCE_ENABLED=true",
                "CC_SESSION_TIMEOUT=15s",
                "CC_ANONYMOUS_SESSION_TIMEOUT=10s",
                "app.session.cleanup-cron=* * * * * *",
                "app.websocket.session-check-interval-ms=300",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class PersistentSessionExpiryTest {

    private static final String SOCKET = "/clipsocket";
    private static final long TIMEOUT_MS = 15_000;
    private static final long ANONYMOUS_TIMEOUT_MS = 10_000;

    @LocalServerPort
    private int port;

    @Autowired
    private JdbcTemplate jdbc;

    private boolean stored(String sessionId) {
        return !jdbc.queryForList(
                "SELECT SESSION_ID FROM SPRING_SESSION WHERE SESSION_ID = ?", String.class, sessionId).isEmpty();
    }

    private long expiryOf(String sessionId) {
        return jdbc.queryForObject(
                "SELECT EXPIRY_TIME FROM SPRING_SESSION WHERE SESSION_ID = ?", Long.class, sessionId);
    }

    private static void awaitTrue(BooleanSupplier condition, long millis, String message)
            throws InterruptedException {
        long deadline = System.currentTimeMillis() + millis;
        while (!condition.getAsBoolean()) {
            if (System.currentTimeMillis() > deadline) {
                throw new AssertionError(message);
            }
            Thread.sleep(100);
        }
    }

    @Test
    void expiredRowsAreRemovedOnTheCleanupSchedule() throws Exception {
        LoginClient anonymous = new LoginClient(port);
        anonymous.openLoginPage();
        LoginClient loggedIn = new LoginClient(port);
        loggedIn.login();
        LoginClient.Socket socket = loggedIn.openSocket(SOCKET);
        assertTrue(stored(anonymous.sessionId()));

        // Nothing reads the anonymous session again; only the cleanup can remove it.
        awaitTrue(() -> !stored(anonymous.sessionId()), ANONYMOUS_TIMEOUT_MS + 5000,
                "the expired session row was never removed");

        // A session that is still alive is left alone.
        assertTrue(stored(loggedIn.sessionId()));
        socket.session().close();
    }

    @Test
    void openSocketKeepsItsLoginFromIdlingOut() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        // Longer than the idle timeout, with no HTTP request in between.
        Thread.sleep(TIMEOUT_MS + 3000);

        assertTrue(socket.isOpen(), "a connected client was dropped for being idle");
        assertTrue(stored(client.sessionId()));
        assertTrue(client.isLoggedIn(), "the login expired under an open socket");
        socket.session().close();
    }

    @Test
    void idleTimeoutRunsAgainOnceTheSocketIsClosed() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(TIMEOUT_MS / 3 + 1000);
        assertTrue(socket.isOpen());

        socket.session().close();
        // Watched in the database: an HTTP request would restart the timeout.
        awaitTrue(() -> !stored(client.sessionId()), TIMEOUT_MS + 5000,
                "the login outlived its idle timeout with no socket open");

        assertFalse(client.isLoggedIn(), "the login outlived its idle timeout with no socket open");
    }

    @Test
    void keepAliveDoesNotChangeTheSessionsTimeoutOrIdentity() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        long firstExpiry = expiryOf(client.sessionId());

        // Restarted once the login has been idle for a third of its timeout.
        awaitTrue(() -> expiryOf(client.sessionId()) > firstExpiry, TIMEOUT_MS,
                "the idle timeout was not restarted");

        var row = jdbc.queryForMap("SELECT MAX_INACTIVE_INTERVAL, EXPIRY_TIME, LAST_ACCESS_TIME, PRINCIPAL_NAME"
                + " FROM SPRING_SESSION WHERE SESSION_ID = ?", client.sessionId());
        assertEquals(15, ((Number) row.get("MAX_INACTIVE_INTERVAL")).intValue());
        assertEquals(LoginClient.ADMIN, row.get("PRINCIPAL_NAME"));
        assertEquals(((Number) row.get("LAST_ACCESS_TIME")).longValue() + TIMEOUT_MS,
                ((Number) row.get("EXPIRY_TIME")).longValue());
        socket.session().close();
    }
}
