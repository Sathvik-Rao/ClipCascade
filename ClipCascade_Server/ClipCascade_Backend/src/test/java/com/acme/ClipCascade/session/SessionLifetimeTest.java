package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;

import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.web.ServerProperties;
import org.springframework.boot.convert.ApplicationConversionService;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.mock.web.MockHttpSession;

import com.acme.clipcascade.config.SessionLifetime;

import jakarta.servlet.http.HttpSessionEvent;

/**
 * A session starts with a short idle timeout and gets the configured one at
 * login. The configured value must survive unchanged: installations rely on
 * long sessions.
 */
class SessionLifetimeTest {

    private static SessionLifetime lifetime(Duration configured, Duration anonymous) {
        ServerProperties server = new ServerProperties();
        server.getServlet().getSession().setTimeout(configured);
        return new SessionLifetime(server, anonymous);
    }

    @Test
    void newSessionsStartShortAndLoginAppliesTheConfiguredTimeout() {
        SessionLifetime lifetime = lifetime(Duration.ofMinutes(1440), Duration.ofMinutes(30));
        MockHttpSession session = new MockHttpSession();

        lifetime.sessionCreated(new HttpSessionEvent(session));
        assertEquals(30 * 60, session.getMaxInactiveInterval());

        lifetime.onLogin(session);
        assertEquals(24 * 60 * 60, session.getMaxInactiveInterval());
    }

    @Test
    void aOneYearTimeoutIsAppliedInFull() {
        SessionLifetime lifetime = lifetime(Duration.ofMinutes(525960), Duration.ofMinutes(30));
        assertEquals(525960 * 60, lifetime.authenticatedSeconds());
        assertEquals(30 * 60, lifetime.anonymousSeconds());
    }

    @Test
    void anonymousSessionsNeverOutliveLoggedInOnes() {
        SessionLifetime lifetime = lifetime(Duration.ofMinutes(5), Duration.ofMinutes(30));
        assertEquals(5 * 60, lifetime.anonymousSeconds());
        assertEquals(5 * 60, lifetime.authenticatedSeconds());
    }

    @Test
    void noConfiguredTimeoutMeansLoggedInSessionsNeverExpireButAnonymousOnesDo() {
        for (Duration configured : new Duration[] { Duration.ZERO, Duration.ofSeconds(-1), null }) {
            SessionLifetime lifetime = lifetime(configured, Duration.ofMinutes(30));
            assertEquals(SessionLifetime.NEVER, lifetime.authenticatedSeconds());
            assertEquals(30 * 60, lifetime.anonymousSeconds());
        }
    }

    @Test
    void anonymousTimeoutMustBePositive() {
        for (Duration anonymous : new Duration[] { Duration.ZERO, Duration.ofMinutes(-1), null }) {
            IllegalStateException error = assertThrows(IllegalStateException.class,
                    () -> lifetime(Duration.ofMinutes(1440), anonymous));
            assertTrue(error.getMessage().contains("CC_ANONYMOUS_SESSION_TIMEOUT"));
        }
    }

    // The conversion service a running application converts setting values with.
    private static ApplicationContextRunner application() {
        return new ApplicationContextRunner()
                .withInitializer(context -> context.getBeanFactory()
                        .setConversionService(ApplicationConversionService.getSharedInstance()))
                .withUserConfiguration(SessionLifetime.class);
    }

    @Test
    void aBareNumberIsReadAsSecondsLikeTheMainSessionTimeout() {
        application()
                .withBean(ServerProperties.class)
                .withPropertyValues("app.session.anonymous-timeout=90")
                .run(context -> assertEquals(90, context.getBean(SessionLifetime.class).anonymousSeconds()));
    }

    @Test
    void theDefaultIsThirtyMinutes() {
        application()
                .withBean(ServerProperties.class, () -> {
                    ServerProperties server = new ServerProperties();
                    server.getServlet().getSession().setTimeout(Duration.ofDays(365));
                    return server;
                })
                .run(context -> assertEquals(30 * 60, context.getBean(SessionLifetime.class).anonymousSeconds()));
    }
}
