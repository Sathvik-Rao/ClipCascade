package com.acme.clipcascade.utils;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.regex.Pattern;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * The value clients send to sign in (docs/LOGIN_FORMAT_2.md).
 *
 * Format 2 is a slow derivation of its own, salted with the username, which
 * the clipboard encryption key cannot be derived from. Format 1 is the
 * unsalted SHA3-512 digest that older clients sent; the server only checks it
 * once more, to move an account that still has it to format 2.
 */
public final class LoginCredential {

    /** The value of the login_format field and of the login page marker. */
    public static final String FORMAT = "2";
    public static final int ITERATIONS = 664_937;

    private static final byte[] SALT_LABEL = "ClipCascade login 2\0".getBytes(StandardCharsets.UTF_8);
    private static final byte[] CREDENTIAL_LABEL = "ClipCascade login credential 2"
            .getBytes(StandardCharsets.UTF_8);
    private static final Pattern CREDENTIAL = Pattern.compile("[0-9a-f]{64}");
    private static final Pattern LEGACY = Pattern.compile("[0-9a-fA-F]{128}");

    private LoginCredential() {
    }

    /** The format 2 credential of a password, as every client computes it. */
    public static String derive(String username, String password) {
        byte[] user = username.getBytes(StandardCharsets.UTF_8);
        byte[] salt = new byte[SALT_LABEL.length + user.length];
        System.arraycopy(SALT_LABEL, 0, salt, 0, SALT_LABEL.length);
        System.arraycopy(user, 0, salt, SALT_LABEL.length, user.length);
        byte[] stretched = pbkdf2Sha256(password.getBytes(StandardCharsets.UTF_8), salt, ITERATIONS);
        return HexFormat.of().formatHex(pbkdf2Sha256(stretched, CREDENTIAL_LABEL, 1));
    }

    /** The format 1 value: lowercase hex SHA3-512 of the UTF-8 password. */
    public static String legacy(String password) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA3-512")
                    .digest(password.getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("SHA3-512 is not available", e);
        }
    }

    /** Whether a value has the shape of a format 2 credential. */
    public static boolean isCredential(String value) {
        return value != null && CREDENTIAL.matcher(value).matches();
    }

    /** Whether a value has the shape of a format 1 (SHA3-512) value. */
    public static boolean isLegacy(String value) {
        return value != null && LEGACY.matcher(value).matches();
    }

    /**
     * PBKDF2-HMAC-SHA256 with a 32-byte result, over raw bytes. The JDK's
     * PBKDF2 takes the password as characters, and the second step of format 2
     * uses 32 arbitrary bytes as the password.
     */
    static byte[] pbkdf2Sha256(byte[] password, byte[] salt, int iterations) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            // An empty HMAC key is zero-padded to the block size, which is the
            // same key as a single zero byte; SecretKeySpec refuses empty keys.
            mac.init(new SecretKeySpec(password.length == 0 ? new byte[1] : password, "HmacSHA256"));
            byte[] block = new byte[32];
            mac.update(salt);
            mac.update(new byte[] { 0, 0, 0, 1 });
            mac.doFinal(block, 0);
            byte[] result = block.clone();
            for (int i = 1; i < iterations; i++) {
                mac.update(block);
                mac.doFinal(block, 0);
                for (int j = 0; j < result.length; j++) {
                    result[j] ^= block[j];
                }
            }
            return result;
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("HmacSHA256 is not available", e);
        }
    }
}
