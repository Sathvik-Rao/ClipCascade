package com.acme.clipcascade.config;

import java.time.Duration;
import java.time.temporal.ChronoUnit;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.web.ServerProperties;
import org.springframework.boot.convert.DurationUnit;
import org.springframework.stereotype.Component;

import jakarta.servlet.http.HttpSession;
import jakarta.servlet.http.HttpSessionEvent;
import jakarta.servlet.http.HttpSessionListener;

/**
 * How long an HTTP session may sit idle, before and after login.
 *
 * Any visitor gets a session without logging in: the login page needs one for
 * its CSRF token. If those lasted as long as a login (a year on some
 * installations), anyone able to reach the server could pile up sessions, in
 * memory or as database rows, for that whole time. A session therefore starts
 * with a short idle timeout and receives the configured one only when a login
 * succeeds.
 */
@Component
public class SessionLifetime implements HttpSessionListener {

    /** Idle timeout value meaning "never expires", for both session stores. */
    public static final int NEVER = -1;

    private final int authenticatedSeconds;
    private final int anonymousSeconds;

    public SessionLifetime(ServerProperties serverProperties,
            @Value("${app.session.anonymous-timeout:30m}") @DurationUnit(ChronoUnit.SECONDS) Duration anonymous) {
        if (anonymous == null || anonymous.getSeconds() <= 0) {
            throw new IllegalStateException(
                    "CC_ANONYMOUS_SESSION_TIMEOUT must be a positive duration of at least one second,"
                            + " for example 30m. It limits how long a session that has not logged in is kept.");
        }
        // Zero or negative means no idle timeout, as it does for the servlet container.
        Duration configured = serverProperties.getServlet().getSession().getTimeout();
        this.authenticatedSeconds = configured == null || configured.getSeconds() <= 0
                ? NEVER
                : clamp(configured.getSeconds());
        // A session that has not logged in never outlives one that has.
        int requested = clamp(anonymous.getSeconds());
        this.anonymousSeconds = this.authenticatedSeconds == NEVER
                ? requested
                : Math.min(requested, this.authenticatedSeconds);
    }

    private static int clamp(long seconds) {
        return (int) Math.min(Integer.MAX_VALUE, seconds);
    }

    /** Idle timeout of a logged-in session in seconds, or {@link #NEVER}. */
    public int authenticatedSeconds() {
        return authenticatedSeconds;
    }

    /** Idle timeout of a session that has not logged in, in seconds. */
    public int anonymousSeconds() {
        return anonymousSeconds;
    }

    /** Gives a session that has just logged in the configured idle timeout. */
    public void onLogin(HttpSession session) {
        session.setMaxInactiveInterval(authenticatedSeconds);
    }

    /**
     * Sessions kept by the servlet container start short. Sessions kept in the
     * database never pass through here; their repository is given the same
     * default instead.
     */
    @Override
    public void sessionCreated(HttpSessionEvent event) {
        event.getSession().setMaxInactiveInterval(anonymousSeconds);
    }
}
