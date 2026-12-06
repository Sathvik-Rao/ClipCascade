package com.acme.clipcascade.config;

import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;

import com.acme.clipcascade.utils.LoginCredential;

/**
 * How account passwords are stored (docs/LOGIN_FORMAT_2.md).
 *
 * A format 2 account stores "{login2}" followed by the BCrypt hash of its
 * 64-character credential. A value without the prefix is a format 1 account:
 * the BCrypt hash of the SHA3-512 digest older clients sent. Such a value is
 * never matched against a format 2 credential; it can only be checked with
 * {@link #matchesLegacy}, once, to move the account to format 2.
 */
public class LoginPasswordEncoder implements PasswordEncoder {

    public static final String PREFIX = "{login2}";

    private final BCryptPasswordEncoder bcrypt;

    public LoginPasswordEncoder(BCryptPasswordEncoder bcrypt) {
        this.bcrypt = bcrypt;
    }

    /** Whether a stored value still belongs to a format 1 account. */
    public static boolean isLegacy(String encoded) {
        return encoded != null && !encoded.startsWith(PREFIX);
    }

    /**
     * Callers check that the value is a format 2 credential first; Spring
     * Security also encodes a dummy value here to time missing accounts like
     * existing ones.
     */
    @Override
    public String encode(CharSequence credential) {
        return PREFIX + bcrypt.encode(credential);
    }

    @Override
    public boolean matches(CharSequence credential, String encoded) {
        return credential != null
                && encoded != null
                && encoded.startsWith(PREFIX)
                && bcrypt.matches(credential, encoded.substring(PREFIX.length()));
    }

    /** Checks a format 1 value (SHA3-512 hex) against a format 1 account. */
    public boolean matchesLegacy(String legacyCredential, String encoded) {
        return LoginCredential.isLegacy(legacyCredential)
                && isLegacy(encoded)
                && bcrypt.matches(legacyCredential, encoded);
    }

    /** Format 1 values are replaced at the first sign-in that proves them. */
    @Override
    public boolean upgradeEncoding(String encoded) {
        return isLegacy(encoded);
    }
}
