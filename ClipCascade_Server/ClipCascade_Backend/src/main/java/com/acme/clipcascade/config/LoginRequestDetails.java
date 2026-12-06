package com.acme.clipcascade.config;

import java.io.Serial;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.security.core.CredentialsContainer;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;
import org.springframework.security.web.authentication.WebAuthenticationDetails;

/**
 * The extra fields of a sign-in request: the format 1 value a client sends
 * once, when the server asks for it, to move its account to format 2, and the
 * username exactly as it was submitted (the login filter trims it before the
 * account is looked up).
 *
 * Authentication details are kept in the session after login, so both values
 * are transient, and the format 1 value is erased as soon as authentication
 * has finished.
 */
public class LoginRequestDetails extends WebAuthenticationDetails implements CredentialsContainer {

    @Serial
    private static final long serialVersionUID = 1L;

    public static final String LEGACY_PASSWORD_PARAMETER = "legacy_password";

    private transient String legacyPassword;

    private final transient String submittedUsername;

    public LoginRequestDetails(HttpServletRequest request) {
        super(request);
        this.legacyPassword = request.getParameter(LEGACY_PASSWORD_PARAMETER);
        this.submittedUsername = request.getParameter(
                UsernamePasswordAuthenticationFilter.SPRING_SECURITY_FORM_USERNAME_KEY);
    }

    public String getLegacyPassword() {
        return legacyPassword;
    }

    public String getSubmittedUsername() {
        return submittedUsername;
    }

    @Override
    public void eraseCredentials() {
        legacyPassword = null;
    }
}
