package com.acme.clipcascade.service;

import static org.springframework.web.socket.server.support.HttpSessionHandshakeInterceptor.HTTP_SESSION_ID_ATTR_NAME;

import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.event.EventListener;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.security.web.authentication.session.SessionFixationProtectionEvent;
import org.springframework.stereotype.Service;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.WebSocketHandler;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.handler.WebSocketHandlerDecorator;
import org.springframework.web.socket.server.support.HttpSessionHandshakeInterceptor;

/**
 * Tracks local transports, so that a login which ends, by logout, revocation
 * or expiry, also loses its live sockets.
 */
@Service
public class LiveWebSocketService {
    private static final Logger logger = LoggerFactory.getLogger(LiveWebSocketService.class);
    /** Set on a socket whose login the previous check round did not find. */
    private static final String LOGIN_MISSED_ONCE = LiveWebSocketService.class.getName() + ".loginMissedOnce";
    private final Map<String, WebSocketSession> sessions = new ConcurrentHashMap<>();
    private final LoginSessions loginSessions;

    public LiveWebSocketService(LoginSessions loginSessions) {
        this.loginSessions = loginSessions;
    }

    private static String loginId(WebSocketSession session) {
        return (String) session.getAttributes().get(HTTP_SESSION_ID_ATTR_NAME);
    }

    /**
     * Whether the HTTP login behind a WebSocket upgrade is still valid. An upgrade
     * can pass HTTP authentication just before a logout, password change or admin
     * revoke runs, and would otherwise keep a live socket afterwards.
     */
    private boolean loginStillValid(WebSocketSession session) throws IOException {
        String loginId = loginId(session);
        return loginId != null && loginSessions.isActive(loginId);
    }

    /**
     * Ties every open socket to the HTTP login it was opened with.
     *
     * The login used to be checked only while a socket connected, so a socket
     * outlived its session for as long as it stayed open. Each round restarts
     * the idle timeout of the logins that still have a socket: a connected
     * client makes no HTTP requests, and must not be logged out for being idle
     * while it is connected. Once its last socket closes, the timeout runs as
     * usual.
     *
     * A socket is closed when two rounds in a row do not find its login. One
     * miss is not proof: logging in again on a session gives it a new id at
     * once, but a database-backed session is stored under that id only when
     * the login response is committed, so a round in between finds neither
     * id. Logout and revocation close sockets directly and do not wait.
     */
    @Scheduled(fixedDelayString = "${app.websocket.session-check-interval-ms:20000}",
            initialDelayString = "${app.websocket.session-check-interval-ms:20000}")
    public void checkLoginSessions() {
        Map<String, List<WebSocketSession>> socketsByLogin = new HashMap<>();
        for (WebSocketSession session : sessions.values()) {
            String loginId = loginId(session);
            if (loginId != null && session.isOpen()) {
                socketsByLogin.computeIfAbsent(loginId, key -> new ArrayList<>()).add(session);
            }
        }

        List<WebSocketSession> ended = new ArrayList<>();
        int failures = 0;
        Exception firstFailure = null;
        for (Map.Entry<String, List<WebSocketSession>> login : socketsByLogin.entrySet()) {
            try {
                if (loginSessions.keepAlive(login.getKey())) {
                    login.getValue().forEach(session -> session.getAttributes().remove(LOGIN_MISSED_ONCE));
                } else {
                    for (WebSocketSession session : login.getValue()) {
                        if (session.getAttributes().putIfAbsent(LOGIN_MISSED_ONCE, Boolean.TRUE) != null) {
                            ended.add(session);
                        }
                    }
                }
            } catch (IOException | RuntimeException ex) {
                // A failed lookup says nothing about the login. Leave its
                // sockets open and ask again on the next round.
                failures++;
                if (firstFailure == null) {
                    firstFailure = ex;
                }
            }
        }
        if (firstFailure != null) {
            logger.warn("Could not check {} of {} login sessions behind open WebSockets;"
                    + " their sockets stay open and are checked again shortly",
                    failures, socketsByLogin.size(), firstFailure);
        }
        ended.forEach(this::disconnect);
    }

    /**
     * Follows a login whose session id changes. Logging in again on a session
     * that is already logged in gives it a new id; the sockets opened under
     * the old id belong to the same login and must not be mistaken for
     * sockets of an ended one. A socket of a different account is left on the
     * old id and closes with it: that login was replaced.
     */
    @EventListener
    public void onLoginIdChanged(SessionFixationProtectionEvent event) {
        String account = event.getAuthentication().getName();
        for (WebSocketSession session : sessions.values()) {
            if (event.getOldSessionId().equals(loginId(session))
                    && session.getPrincipal() != null
                    && account.equals(session.getPrincipal().getName())) {
                session.getAttributes().put(HTTP_SESSION_ID_ATTR_NAME, event.getNewSessionId());
            }
        }
    }

    public HttpSessionHandshakeInterceptor sessionHandshakeInterceptor() {
        return new HttpSessionHandshakeInterceptor(List.of());
    }

    public WebSocketHandler decorate(WebSocketHandler handler) {
        return new WebSocketHandlerDecorator(handler) {
            @Override
            public void afterConnectionEstablished(WebSocketSession session) throws Exception {
                sessions.put(session.getId(), session);
                try {
                    super.afterConnectionEstablished(session);
                    if (session.isOpen() && !loginStillValid(session)) {
                        disconnect(session);
                    }
                } catch (Exception ex) {
                    sessions.remove(session.getId(), session);
                    throw ex;
                } finally {
                    if (!session.isOpen()) {
                        sessions.remove(session.getId(), session);
                    }
                }
            }

            @Override
            public void afterConnectionClosed(WebSocketSession session, CloseStatus status) throws Exception {
                sessions.remove(session.getId(), session);
                super.afterConnectionClosed(session, status);
            }
        };
    }

    public void disconnectUser(String username) {
        sessions.values().stream()
                .filter(session -> session.getPrincipal() != null
                        && username.equals(session.getPrincipal().getName()))
                .forEach(this::disconnect);
    }

    public void disconnectLogin(String loginId) {
        sessions.values().stream()
                .filter(session -> loginId.equals(loginId(session)))
                .forEach(this::disconnect);
    }

    public void disconnectAll() {
        sessions.values().forEach(this::disconnect);
    }

    private void disconnect(WebSocketSession session) {
        try {
            session.close(new CloseStatus(1008, "Session revoked"));
        } catch (IOException | RuntimeException ex) {
            // One socket that cannot be closed must not keep the rest open.
            logger.warn("Could not close a WebSocket connection whose login ended", ex);
        }
    }
}
