package com.acme.clipcascade.service;

import java.io.IOException;
import java.time.Duration;

import org.apache.catalina.Context;
import org.apache.catalina.Manager;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.web.embedded.tomcat.TomcatContextCustomizer;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.core.session.SessionInformation;
import org.springframework.security.core.session.SessionRegistry;
import org.springframework.session.Session;
import org.springframework.session.SessionRepository;
import org.springframework.session.jdbc.JdbcIndexedSessionRepository;
import org.springframework.stereotype.Service;

/**
 * The HTTP login sessions as live WebSockets need them: is the login behind a
 * socket still valid, and keep it from idling out while the socket is open.
 *
 * A socket sends no HTTP requests, so the session it was opened with would
 * otherwise reach its idle timeout under a client that never disconnected.
 * Covers both stores: the servlet container's in-memory sessions and the
 * database-backed ones.
 */
@Service
public class LoginSessions implements TomcatContextCustomizer {

    // Moves only the two time columns. Loading the session and saving it back
    // would also rewrite its id, timeout and principal with the values read,
    // undoing a login that changed them in between.
    private static final String KEEP_ALIVE = """
            UPDATE SPRING_SESSION
            SET LAST_ACCESS_TIME = ?, EXPIRY_TIME = ? + CAST(MAX_INACTIVE_INTERVAL AS BIGINT) * 1000
            WHERE SESSION_ID = ? AND MAX_INACTIVE_INTERVAL >= 0
            """;

    // A database-backed session is written at most this often, and always
    // well before its idle timeout.
    private static final long LONGEST_REFRESH_GAP_MS = Duration.ofMinutes(5).toMillis();

    // Resolved on first use: the session registry is built by the security
    // configuration, which depends on the WebSocket service that uses this class.
    private final ObjectProvider<JdbcIndexedSessionRepository> repositories;
    private final ObjectProvider<SessionRegistry> sessionRegistry;
    private final ObjectProvider<JdbcTemplate> jdbc;
    private volatile Context container;

    public LoginSessions(ObjectProvider<JdbcIndexedSessionRepository> repositories,
            ObjectProvider<SessionRegistry> sessionRegistry, ObjectProvider<JdbcTemplate> jdbc) {
        this.repositories = repositories;
        this.sessionRegistry = sessionRegistry;
        this.jdbc = jdbc;
    }

    /** Remembers the web application, whose session manager holds the in-memory sessions. */
    @Override
    public void customize(Context context) {
        this.container = context;
    }

    /** Whether the login is still valid. Does not extend it. */
    public boolean isActive(String loginId) throws IOException {
        return check(loginId, false);
    }

    /**
     * Whether the login is still valid, restarting its idle timeout if it is.
     * Called on behalf of an open socket.
     */
    public boolean keepAlive(String loginId) throws IOException {
        return check(loginId, true);
    }

    private boolean check(String loginId, boolean keepAlive) throws IOException {
        JdbcIndexedSessionRepository repository = repositories.getIfAvailable();
        return repository != null
                ? checkPersistent(repository, loginId, keepAlive)
                : checkInMemory(loginId, keepAlive);
    }

    private <S extends Session> boolean checkPersistent(SessionRepository<S> repository,
            String loginId, boolean keepAlive) {
        // Null for a deleted session and for an expired one.
        S session = repository.findById(loginId);
        if (session == null) {
            return false;
        }
        Duration timeout = session.getMaxInactiveInterval();
        if (keepAlive && !timeout.isNegative()) {
            long now = System.currentTimeMillis();
            long idle = now - session.getLastAccessedTime().toEpochMilli();
            if (idle >= Math.min(LONGEST_REFRESH_GAP_MS, timeout.toMillis() / 3)) {
                jdbc.getObject().update(KEEP_ALIVE, now, now, loginId);
            }
        }
        return true;
    }

    private boolean checkInMemory(String loginId, boolean keepAlive) throws IOException {
        SessionRegistry registry = sessionRegistry.getIfAvailable();
        if (registry != null) {
            // Absent once the session is destroyed; expired once it is revoked.
            SessionInformation login = registry.getSessionInformation(loginId);
            if (login == null || login.isExpired()) {
                return false;
            }
        }
        Context context = container;
        Manager manager = context == null ? null : context.getManager();
        if (manager == null) {
            // Not running in the embedded container: the registry is all there is.
            return true;
        }
        org.apache.catalina.Session session = manager.findSession(loginId);
        // isValid() also expires a session that is past its idle timeout.
        if (session == null || !session.isValid()) {
            return false;
        }
        if (keepAlive) {
            // What the container does around every request made with the session.
            session.access();
            session.endAccess();
        }
        return true;
    }
}
