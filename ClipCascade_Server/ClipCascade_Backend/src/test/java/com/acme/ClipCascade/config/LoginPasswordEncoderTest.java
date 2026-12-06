package com.acme.ClipCascade.config;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import java.util.Optional;

import org.junit.jupiter.api.Test;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

import com.acme.clipcascade.config.HashConfig;
import com.acme.clipcascade.config.LoginPasswordEncoder;
import com.acme.clipcascade.constants.RoleConstants;
import com.acme.clipcascade.constants.ServerConstants;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.repo.UserRepo;
import com.acme.clipcascade.service.UserService;
import com.acme.clipcascade.utils.LoginCredential;

/**
 * How account passwords are stored in format 2, and how format 1 values are
 * told apart from them (docs/LOGIN_FORMAT_2.md).
 */
class LoginPasswordEncoderTest {

    // The server's own BCrypt settings, including how it cuts input to 72 bytes.
    private final BCryptPasswordEncoder bcrypt = new HashConfig().passwordEncoder();
    private final LoginPasswordEncoder encoder = new LoginPasswordEncoder(bcrypt);

    private static final String CREDENTIAL = "c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef";
    private static final String OTHER_CREDENTIAL = "ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49";

    @Test
    void storesTheCredentialUnderBcryptWithThePrefix() {
        String stored = encoder.encode(CREDENTIAL);

        assertTrue(stored.startsWith(LoginPasswordEncoder.PREFIX + "$2b$12$"));
        assertTrue(encoder.matches(CREDENTIAL, stored));
        assertFalse(encoder.matches(OTHER_CREDENTIAL, stored));
        assertFalse(LoginPasswordEncoder.isLegacy(stored));
        assertFalse(encoder.upgradeEncoding(stored));
    }

    @Test
    void neverMatchesACredentialAgainstAFormat1Value() {
        // Even a value that BCrypt would accept counts as format 1 without the prefix.
        String unprefixed = bcrypt.encode(CREDENTIAL);

        assertTrue(LoginPasswordEncoder.isLegacy(unprefixed));
        assertFalse(encoder.matches(CREDENTIAL, unprefixed));
        assertTrue(encoder.upgradeEncoding(unprefixed));
    }

    @Test
    void checksAFormat1ProofOnlyAgainstAFormat1Value() {
        String digest = LoginCredential.legacy("an old password");
        String format1 = bcrypt.encode(digest); // as format 1 servers stored it

        assertTrue(encoder.matchesLegacy(digest, format1));
        assertFalse(encoder.matchesLegacy(LoginCredential.legacy("another password"), format1));
        assertFalse(encoder.matchesLegacy(CREDENTIAL, bcrypt.encode(CREDENTIAL)));
        assertFalse(encoder.matchesLegacy(digest, LoginPasswordEncoder.PREFIX + format1));
        assertFalse(encoder.matchesLegacy(null, format1));
    }

    @Test
    void recognisesTheDefaultAdminPasswordInBothFormats() {
        UserRepo repo = mock(UserRepo.class);
        UserService users = new UserService(repo, encoder);
        String password = ServerConstants.DEFAULT_ADMIN_PASSWORD;

        when(repo.findById("admin")).thenReturn(Optional.of(new Users(
                "admin", encoder.encode(LoginCredential.derive("admin", password)), RoleConstants.ADMIN)));
        assertTrue(users.usesDefaultAdminPassword("admin"));

        when(repo.findById("admin")).thenReturn(Optional.of(new Users(
                "admin", bcrypt.encode(LoginCredential.legacy(password)), RoleConstants.ADMIN)));
        assertTrue(users.usesDefaultAdminPassword("admin"));

        when(repo.findById("admin")).thenReturn(Optional.of(new Users(
                "admin", encoder.encode(LoginCredential.derive("admin", "a changed password")),
                RoleConstants.ADMIN)));
        assertFalse(users.usesDefaultAdminPassword("admin"));

        when(repo.findById("admin")).thenReturn(Optional.of(new Users(
                "admin", bcrypt.encode(LoginCredential.legacy("a changed password")), RoleConstants.ADMIN)));
        assertFalse(users.usesDefaultAdminPassword("admin"));

        when(repo.findById("someone")).thenReturn(Optional.of(new Users(
                "someone", encoder.encode(LoginCredential.derive("someone", password)), RoleConstants.USER)));
        assertFalse(users.usesDefaultAdminPassword("someone"));
    }
}
