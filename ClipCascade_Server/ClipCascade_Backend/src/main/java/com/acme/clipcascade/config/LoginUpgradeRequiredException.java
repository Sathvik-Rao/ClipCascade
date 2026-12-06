package com.acme.clipcascade.config;

import java.io.Serial;

import org.springframework.security.core.AuthenticationException;

/**
 * The account still has a format 1 password: the client must send the same
 * request again with legacy_password to move it to format 2.
 */
public class LoginUpgradeRequiredException extends AuthenticationException {

    @Serial
    private static final long serialVersionUID = 1L;

    public LoginUpgradeRequiredException() {
        super("The account has a format 1 password; send legacy_password to move it to format 2");
    }
}
