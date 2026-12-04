package com.acme.clipcascade.service;

import static org.springframework.web.socket.server.support.HttpSessionHandshakeInterceptor.HTTP_SESSION_ID_ATTR_NAME;

import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.security.core.session.SessionInformation;
import org.springframework.security.core.session.SessionRegistry;
import org.springframework.session.jdbc.JdbcIndexedSessionRepository;
import org.springframework.stereotype.Service;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.WebSocketHandler;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.handler.WebSocketHandlerDecorator;
import org.springframework.web.socket.server.support.HttpSessionHandshakeInterceptor;

/** Tracks local transports so revoking a login also disconnects its live sockets. */
@Service
public class LiveWebSocketService {
    private static final Logger logger = LoggerFactory.getLogger(LiveWebSocketService.class);
    private final Map<String, WebSocketSession> sessions = new ConcurrentHashMap<>();
    private final JdbcIndexedSessionRepository persistentSessions;
    // Looked up lazily: the registry is built by the security configuration,
    // which itself depends on this service.
    private final ObjectProvider<SessionRegistry> sessionRegistry;

    public LiveWebSocketService(ObjectProvider<JdbcIndexedSessionRepository> repositories,
            ObjectProvider<SessionRegistry> sessionRegistry) {
        this.persistentSessions = repositories.getIfAvailable();
        this.sessionRegistry = sessionRegistry;
    }

    /**
     * Whether the HTTP login behind a WebSocket upgrade is still valid. An upgrade
     * can pass HTTP authentication just before a logout, password change or admin
     * revoke runs, and would otherwise keep a live socket afterwards.
     */
    private boolean loginStillValid(WebSocketSession session) {
        String loginId = (String) session.getAttributes().get(HTTP_SESSION_ID_ATTR_NAME);
        if (loginId == null) {
            return false;
        }
        if (persistentSessions != null) {
            return persistentSessions.findById(loginId) != null;
        }
        SessionRegistry registry = sessionRegistry.getIfAvailable();
        if (registry == null) {
            return true;
        }
        SessionInformation info = registry.getSessionInformation(loginId);
        return info != null && !info.isExpired();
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
                .filter(session -> loginId.equals(session.getAttributes().get(HTTP_SESSION_ID_ATTR_NAME)))
                .forEach(this::disconnect);
    }

    public void disconnectAll() {
        sessions.values().forEach(this::disconnect);
    }

    private void disconnect(WebSocketSession session) {
        try {
            session.close(new CloseStatus(1008, "Session revoked"));
        } catch (IOException ex) {
            logger.warn("Could not close a revoked WebSocket connection", ex);
        }
    }
}
