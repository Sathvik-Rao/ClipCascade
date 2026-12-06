package com.acme.ClipCascade.utils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HexFormat;

import javax.crypto.Mac;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;
import javax.crypto.spec.SecretKeySpec;

import org.junit.jupiter.api.Test;

import com.acme.clipcascade.utils.LoginCredential;

/**
 * The sign-in credential of format 2 (docs/LOGIN_FORMAT_2.md). The vectors are
 * the ones the design document publishes; the desktop and Android apps and the
 * web pages test against the same values.
 */
class LoginCredentialTest {

    private static final String UNICODE_USERNAME = "Ünïcødé";
    private static final String UNICODE_PASSWORD =
            "пароль 🔑 Ünïcødé";

    private static final String[][] VECTORS = {
            { "admin", "test-admin-password",
                    "ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49" },
            { "alice", "correct horse battery staple",
                    "c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef" },
            { UNICODE_USERNAME, UNICODE_PASSWORD,
                    "7c564f36879181cc603cf288a1e8b929c91180d6e90ce2b71b7c383c180adc4f" },
            { "admin", "admin123",
                    "e4c7571b273fb9b4b27fa6c73f41e0055d9b042dfe412796ca8ee8a06b418b06" },
    };

    @Test
    void matchesThePublishedVectors() {
        for (String[] vector : VECTORS) {
            assertEquals(vector[2], LoginCredential.derive(vector[0], vector[1]), vector[0]);
        }
    }

    /** The same definition computed with the JDK's own PBKDF2, not the server's. */
    @Test
    void matchesTheDefinitionComputedWithTheJdk() throws Exception {
        ByteArrayOutputStream salt = new ByteArrayOutputStream();
        salt.write("ClipCascade login 2".getBytes(StandardCharsets.UTF_8));
        salt.write(0);
        salt.write(UNICODE_USERNAME.getBytes(StandardCharsets.UTF_8));

        byte[] stretched = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
                .generateSecret(new PBEKeySpec(
                        UNICODE_PASSWORD.toCharArray(), salt.toByteArray(), LoginCredential.ITERATIONS, 256))
                .getEncoded();

        // PBKDF2 with one iteration and one block is HMAC(key, salt || INT(1)).
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(stretched, "HmacSHA256"));
        mac.update("ClipCascade login credential 2".getBytes(StandardCharsets.UTF_8));
        String expected = HexFormat.of().formatHex(mac.doFinal(new byte[] { 0, 0, 0, 1 }));

        assertEquals(expected, LoginCredential.derive(UNICODE_USERNAME, UNICODE_PASSWORD));
    }

    @Test
    void takesTheUsernameAndPasswordAsTyped() {
        String base = LoginCredential.derive("bob", "pw");
        assertNotEquals(base, LoginCredential.derive("Bob", "pw"));
        assertNotEquals(base, LoginCredential.derive("bob ", "pw"));
        assertNotEquals(base, LoginCredential.derive("bob", "pw "));
    }

    @Test
    void legacyIsTheFormat1Digest() {
        assertEquals("5ec73815fe122068a506d57c351bdae988495237ba77b483e2ae01c3df3e7899"
                + "9e9870990b7d99a86906b6cbe2080b1ca5487646bdc70bba185e069f87260dea",
                LoginCredential.legacy("admin123"));
    }

    @Test
    void tellsTheTwoFormatsApart() {
        String credential = VECTORS[0][2];
        String legacy = LoginCredential.legacy("admin123");

        assertTrue(LoginCredential.isCredential(credential));
        assertFalse(LoginCredential.isCredential(credential.toUpperCase()));
        assertFalse(LoginCredential.isCredential(credential.substring(1)));
        assertFalse(LoginCredential.isCredential(credential + "0"));
        assertFalse(LoginCredential.isCredential(legacy));
        assertFalse(LoginCredential.isCredential(null));

        assertTrue(LoginCredential.isLegacy(legacy));
        assertTrue(LoginCredential.isLegacy(legacy.toUpperCase()));
        assertFalse(LoginCredential.isLegacy(credential));
        assertFalse(LoginCredential.isLegacy(legacy.substring(1)));
        assertFalse(LoginCredential.isLegacy(null));
    }
}
