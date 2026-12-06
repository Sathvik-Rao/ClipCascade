package com.acme.clipcascade.config;

import org.springframework.security.authentication.BadCredentialsException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.authentication.dao.DaoAuthenticationProvider;
import org.springframework.security.core.AuthenticationException;
import org.springframework.security.core.userdetails.UserDetails;
import org.springframework.security.core.userdetails.UserDetailsPasswordService;
import org.springframework.security.core.userdetails.UserDetailsService;

/**
 * Checks format 2 credentials, and moves format 1 accounts to format 2
 * (docs/LOGIN_FORMAT_2.md).
 *
 * The password field always carries the format 2 credential. For an account
 * that still stores a format 1 value, the first attempt fails with
 * {@link LoginUpgradeRequiredException}; the client then repeats it with
 * legacy_password, and when that matches, Spring Security's password upgrade
 * step stores the encoded format 2 credential in place of the old value
 * (LoginPasswordEncoder.upgradeEncoding is true only for format 1 values).
 * The username salts that credential, so an account moves only when it was
 * submitted exactly as stored: the login filter trims it before the lookup,
 * and a credential derived from a padded name would lock out every device
 * that types the real one.
 *
 * The lockout checks run before this, so every attempt counts, including the
 * one answered with an upgrade request.
 */
public class LoginAuthenticationProvider extends DaoAuthenticationProvider {

    private final LoginPasswordEncoder encoder;

    public LoginAuthenticationProvider(
            UserDetailsService userDetailsService,
            UserDetailsPasswordService userDetailsPasswordService,
            LoginPasswordEncoder encoder) {

        super(userDetailsService);
        setPasswordEncoder(encoder);
        setUserDetailsPasswordService(userDetailsPasswordService);
        this.encoder = encoder;
    }

    @Override
    protected void additionalAuthenticationChecks(
            UserDetails user,
            UsernamePasswordAuthenticationToken authentication) throws AuthenticationException {

        if (authentication.getCredentials() == null) {
            throw badCredentials();
        }
        String credential = authentication.getCredentials().toString();
        String stored = user.getPassword();

        if (!LoginPasswordEncoder.isLegacy(stored)) {
            if (!encoder.matches(credential, stored)) {
                throw badCredentials();
            }
            return;
        }

        LoginRequestDetails details = authentication.getDetails() instanceof LoginRequestDetails d ? d : null;
        String legacy = details != null ? details.getLegacyPassword() : null;
        if (legacy == null) {
            throw new LoginUpgradeRequiredException();
        }
        if (!encoder.matchesLegacy(legacy, stored)
                || !user.getUsername().equals(details.getSubmittedUsername())) {
            throw badCredentials();
        }
        // Proven: createSuccessAuthentication stores the format 2 credential.
    }

    private BadCredentialsException badCredentials() {
        return new BadCredentialsException(this.messages.getMessage(
                "AbstractUserDetailsAuthenticationProvider.badCredentials", "Bad credentials"));
    }
}
