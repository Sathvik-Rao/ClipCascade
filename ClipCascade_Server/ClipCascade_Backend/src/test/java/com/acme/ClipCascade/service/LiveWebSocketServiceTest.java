package com.acme.ClipCascade.service;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.io.IOException;
import java.security.Principal;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.TransientDataAccessResourceException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.web.authentication.session.SessionFixationProtectionEvent;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.WebSocketHandler;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.server.support.HttpSessionHandshakeInterceptor;

import com.acme.clipcascade.service.LiveWebSocketService;
import com.acme.clipcascade.service.LoginSessions;

/**
 * The periodic check that ties open sockets to their login. The store behind
 * it is replaced here, to drive the cases a real server cannot produce on
 * demand: a lookup that fails.
 */
class LiveWebSocketServiceTest {

    private final LoginSessions logins = mock(LoginSessions.class);
    private final LiveWebSocketService service = new LiveWebSocketService(logins);
    private WebSocketHandler handler;

    @BeforeEach
    void everyLoginIsValidWhileSocketsConnect() throws Exception {
        when(logins.isActive(anyString())).thenReturn(true);
        handler = service.decorate(mock(WebSocketHandler.class));
    }

    private WebSocketSession socket(String id, String loginId, String account) throws Exception {
        WebSocketSession session = mock(WebSocketSession.class);
        Map<String, Object> attributes = new ConcurrentHashMap<>();
        attributes.put(HttpSessionHandshakeInterceptor.HTTP_SESSION_ID_ATTR_NAME, loginId);
        Principal principal = () -> account;
        AtomicBoolean open = new AtomicBoolean(true);
        when(session.getId()).thenReturn(id);
        when(session.getAttributes()).thenReturn(attributes);
        when(session.getPrincipal()).thenReturn(principal);
        when(session.isOpen()).thenAnswer(call -> open.get());
        doAnswer(call -> {
            open.set(false);
            return null;
        }).when(session).close(any(CloseStatus.class));
        handler.afterConnectionEstablished(session);
        return session;
    }

    @Test
    void failedLookupLeavesSocketsOpenAndIsRetried() throws Exception {
        WebSocketSession unknown = socket("s1", "login-unknown", "alice");
        WebSocketSession ended = socket("s2", "login-ended", "bob");
        WebSocketSession valid = socket("s3", "login-valid", "carol");
        when(logins.keepAlive("login-unknown"))
                .thenThrow(new TransientDataAccessResourceException("database unavailable"));
        when(logins.keepAlive("login-ended")).thenReturn(false);
        when(logins.keepAlive("login-valid")).thenReturn(true);

        service.checkLoginSessions();
        service.checkLoginSessions();

        // One failed check must not take the other logins' results with it,
        // in either direction.
        verify(unknown, never()).close(any(CloseStatus.class));
        verify(valid, never()).close(any(CloseStatus.class));
        verify(ended).close(any(CloseStatus.class));

        // The failed login is asked about again on every round.
        verify(logins, times(2)).keepAlive("login-unknown");
    }

    @Test
    void everyLookupFailingClosesNothing() throws Exception {
        WebSocketSession first = socket("s1", "login-1", "alice");
        WebSocketSession second = socket("s2", "login-2", "bob");
        when(logins.keepAlive(anyString())).thenThrow(new IOException("session store unavailable"));

        service.checkLoginSessions();

        verify(first, never()).close(any(CloseStatus.class));
        verify(second, never()).close(any(CloseStatus.class));
    }

    @Test
    void socketsOfAnEndedLoginAreAllClosedOnce() throws Exception {
        WebSocketSession first = socket("s1", "login-1", "alice");
        WebSocketSession second = socket("s2", "login-1", "alice");
        when(logins.keepAlive("login-1")).thenReturn(false);

        service.checkLoginSessions();
        service.checkLoginSessions();
        service.checkLoginSessions();

        // One lookup per login and round, however many sockets it has; closed
        // sockets are not looked up again.
        verify(logins, times(2)).keepAlive("login-1");
        verify(first, times(1)).close(any(CloseStatus.class));
        verify(second, times(1)).close(any(CloseStatus.class));
    }

    @Test
    void endedLoginIsClosedWithThePolicyViolationStatus() throws Exception {
        WebSocketSession session = socket("s1", "login-1", "alice");
        when(logins.keepAlive("login-1")).thenReturn(false);

        service.checkLoginSessions();
        service.checkLoginSessions();

        var status = org.mockito.ArgumentCaptor.forClass(CloseStatus.class);
        verify(session).close(status.capture());
        assertEquals(1008, status.getValue().getCode());
    }

    @Test
    void oneMissedRoundIsNotEnoughToClose() throws Exception {
        WebSocketSession session = socket("s1", "login-1", "alice");
        when(logins.keepAlive("login-1")).thenReturn(false, true, false, false);

        service.checkLoginSessions();
        verify(session, never()).close(any(CloseStatus.class));

        // Found again: the miss is forgotten, so the next one starts over.
        service.checkLoginSessions();
        service.checkLoginSessions();
        verify(session, never()).close(any(CloseStatus.class));

        service.checkLoginSessions();
        verify(session).close(any(CloseStatus.class));
    }

    @Test
    void socketSurvivesARoundThatRacesALoginOnTheSameSession() throws Exception {
        WebSocketSession session = socket("s1", "old-id", "alice");
        // The round reads the old id just after the login renamed it, and the
        // new id before the login's response has stored it.
        when(logins.keepAlive("old-id")).thenReturn(false);
        when(logins.keepAlive("new-id")).thenReturn(true);

        service.checkLoginSessions();
        service.onLoginIdChanged(new SessionFixationProtectionEvent(
                new UsernamePasswordAuthenticationToken("alice", null), "old-id", "new-id"));
        service.checkLoginSessions();
        service.checkLoginSessions();

        verify(session, never()).close(any(CloseStatus.class));
    }

    @Test
    void socketFollowsItsLoginToANewSessionId() throws Exception {
        WebSocketSession own = socket("s1", "old-id", "alice");
        WebSocketSession other = socket("s2", "old-id", "bob");

        service.onLoginIdChanged(new SessionFixationProtectionEvent(
                new UsernamePasswordAuthenticationToken("alice", null), "old-id", "new-id"));

        assertEquals("new-id", own.getAttributes().get(HttpSessionHandshakeInterceptor.HTTP_SESSION_ID_ATTR_NAME));
        // The session now belongs to another account's login: this socket's
        // own login was replaced, so it stays on the id that no longer exists.
        assertEquals("old-id", other.getAttributes().get(HttpSessionHandshakeInterceptor.HTTP_SESSION_ID_ATTR_NAME));
    }
}
