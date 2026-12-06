package com.acme.clipcascade.config;

import java.io.IOException;
import java.nio.charset.StandardCharsets;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.security.core.AuthenticationException;
import org.springframework.security.web.DefaultRedirectStrategy;
import org.springframework.security.web.RedirectStrategy;
import org.springframework.security.web.authentication.AuthenticationFailureHandler;

/**
 * A failed sign-in goes back to the login page as before, except when the
 * account still has to be moved to format 2: that is answered with 409 and a
 * machine-readable reason, so the client can repeat the request with
 * legacy_password (docs/LOGIN_FORMAT_2.md).
 *
 * The exception is not kept in the session, unlike Spring Security's default
 * handler: since Spring Security 6.5 it carries the failed request, password
 * field included, and the session would keep that value (in the database,
 * when sessions are persisted) after a later successful sign-in. The login
 * page shows a fixed message and does not need it.
 */
public class LoginFailureHandler implements AuthenticationFailureHandler {

    static final String UPGRADE_REQUIRED_BODY = "{\"error\":\"login_upgrade_required\"}";
    static final String FAILURE_URL = "/login?error";

    private final RedirectStrategy redirectStrategy = new DefaultRedirectStrategy();

    @Override
    public void onAuthenticationFailure(
            HttpServletRequest request,
            HttpServletResponse response,
            AuthenticationException exception) throws IOException {

        if (exception instanceof LoginUpgradeRequiredException) {
            response.setStatus(HttpServletResponse.SC_CONFLICT);
            response.setHeader("Cache-Control", "no-store");
            response.setContentType("application/json");
            response.getOutputStream().write(UPGRADE_REQUIRED_BODY.getBytes(StandardCharsets.UTF_8));
            return;
        }
        redirectStrategy.sendRedirect(request, response, FAILURE_URL);
    }
}
