package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.apache.catalina.Container;
import org.apache.catalina.Context;
import org.apache.catalina.Manager;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.boot.web.embedded.tomcat.TomcatWebServer;
import org.springframework.boot.web.servlet.context.ServletWebServerApplicationContext;
import org.springframework.web.socket.CloseStatus;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;

/**
 * Sessions kept by the servlet container, the default store: their lifetime
 * before and after login, and how open WebSockets follow them.
 *
 * The idle timeout is three seconds and sockets are checked every 300 ms, so
 * that expiry and keep-alive can be observed in a test.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:sessions_in_memory;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_SESSION_TIMEOUT=3s",
                "CC_ANONYMOUS_SESSION_TIMEOUT=2s",
                "app.websocket.session-check-interval-ms=300",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class InMemorySessionsTest {

    private static final String SOCKET = "/clipsocket";

    @LocalServerPort
    private int port;

    @Autowired
    private ServletWebServerApplicationContext server;

    private Manager sessions() {
        TomcatWebServer tomcat = (TomcatWebServer) server.getWebServer();
        for (Container child : tomcat.getTomcat().getHost().findChildren()) {
            if (child instanceof Context context) {
                return context.getManager();
            }
        }
        throw new AssertionError("no web application context");
    }

    @Test
    void sessionStartsShortAndGetsTheConfiguredTimeoutAtLogin() throws Exception {
        LoginClient client = new LoginClient(port);

        client.openLoginPage();
        String anonymousId = client.sessionId();
        assertEquals(2, sessions().findSession(anonymousId).getMaxInactiveInterval());

        client.login();
        assertNotEquals(anonymousId, client.sessionId());
        assertEquals(3, sessions().findSession(client.sessionId()).getMaxInactiveInterval());
    }

    @Test
    void anonymousSessionIsDroppedAfterItsShortTimeout() throws Exception {
        LoginClient client = new LoginClient(port);
        client.openLoginPage();
        String id = client.sessionId();

        Thread.sleep(2500);

        org.apache.catalina.Session session = sessions().findSession(id);
        assertTrue(session == null || !session.isValid());
    }

    @Test
    void openSocketKeepsItsLoginFromIdlingOut() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        // More than twice the idle timeout, with no HTTP request in between.
        Thread.sleep(7000);

        assertTrue(socket.isOpen(), "a connected client was dropped for being idle");
        assertTrue(client.isLoggedIn(), "the login expired under an open socket");
        socket.session().close();
    }

    @Test
    void idleTimeoutRunsAgainOnceTheSocketIsClosed() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(4000);
        assertTrue(socket.isOpen());

        socket.session().close();
        Thread.sleep(4500);

        assertFalse(client.isLoggedIn(), "the login outlived its idle timeout with no socket open");
    }

    @Test
    void socketIsClosedWhenItsLoginEnds() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(600);
        assertTrue(socket.isOpen());

        // The session ends without any of the explicit logout or revoke paths.
        sessions().findSession(client.sessionId()).expire();

        CloseStatus status = socket.awaitClose(5);
        assertEquals(1008, status.getCode());
        assertNull(sessions().findSession(client.sessionId()));
    }

    @Test
    void loggingInAgainOnTheSameSessionKeepsItsSocket() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        String firstId = client.sessionId();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        // The session id changes at every login; the login behind the socket continues.
        client.login();
        assertNotEquals(firstId, client.sessionId());
        assertNotNull(sessions().findSession(client.sessionId()));
        Thread.sleep(1500);
        assertTrue(socket.isOpen(), "the socket was closed although its login continued");

        // The socket now follows the new id, so logging out still closes it.
        client.logout();
        assertEquals(1008, socket.awaitClose(5).getCode());
    }
}
