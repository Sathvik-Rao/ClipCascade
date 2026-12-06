package com.acme.ClipCascade.controller;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.net.URI;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.InitializingBean;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.ApplicationContext;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.authentication.BadCredentialsException;
import org.springframework.security.core.userdetails.UserDetails;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;
import com.acme.clipcascade.config.LoginPasswordEncoder;
import com.acme.clipcascade.service.MyUserDetailsService;
import com.acme.clipcascade.utils.LoginCredential;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * Sign-in format 2 over real HTTP (docs/LOGIN_FORMAT_2.md): what older
 * clients are told, how an account stored in format 1 moves to format 2, and
 * the routes that store a password. Sessions are kept in the database, so the
 * test can check what a session stores after a sign-in.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:login_format;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_SESSION_PERSISTENCE_ENABLED=true",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class LoginFormatTest {

    private static final ObjectMapper JSON = new ObjectMapper();

    @LocalServerPort
    private int port;

    @Autowired
    private JdbcTemplate jdbc;

    @Autowired
    private BCryptPasswordEncoder bcrypt;

    @Autowired
    private ApplicationContext context;

    @Autowired
    private MyUserDetailsService userDetailsService;

    @Autowired
    private LoginPasswordEncoder loginPasswordEncoder;

    private String storedPassword(String username) {
        return jdbc.queryForObject("SELECT password FROM users WHERE username = ?", String.class, username);
    }

    /** Stores the account the way format 1 servers did: BCrypt of the SHA3-512 digest. */
    private void storeInFormat1(String username, String password) {
        assertEquals(1, jdbc.update("UPDATE users SET password = ? WHERE username = ?",
                bcrypt.encode(LoginCredential.legacy(password)), username));
    }

    /** Fails if a session stored in the database holds any of the values, in any attribute. */
    private void assertSessionHoldsNone(String sessionId, String... values) {
        List<Map<String, Object>> attributes = jdbc.queryForList(
                "SELECT a.ATTRIBUTE_NAME, a.ATTRIBUTE_BYTES FROM SPRING_SESSION_ATTRIBUTES a "
                        + "JOIN SPRING_SESSION s ON a.SESSION_PRIMARY_ID = s.PRIMARY_ID WHERE s.SESSION_ID = ?",
                sessionId);
        assertFalse(attributes.isEmpty(), "the session was not stored");
        for (Map<String, Object> row : attributes) {
            String bytes = new String((byte[]) row.get("ATTRIBUTE_BYTES"), StandardCharsets.ISO_8859_1);
            for (String value : values) {
                assertFalse(bytes.contains(value),
                        "session attribute " + row.get("ATTRIBUTE_NAME") + " holds " + value);
            }
        }
    }

    private LoginClient admin() throws Exception {
        LoginClient admin = new LoginClient(port);
        admin.login();
        return admin;
    }

    private static HttpResponse<String> sendJson(
            LoginClient client, String method, String path, Map<String, String> body) throws Exception {
        return client.sendJson(method, path, JSON.writeValueAsString(body));
    }

    private void createUser(String username, String password) throws Exception {
        HttpResponse<String> response = sendJson(admin(), "POST", "/admin/register-user", Map.of(
                "username", username,
                "password", LoginCredential.derive(username, password),
                "role", "USER"));
        assertEquals(200, response.statusCode(), response.body());
    }

    private static void assertSignedIn(HttpResponse<String> response) {
        assertEquals(302, response.statusCode(), response.body());
        assertEquals("/", URI.create(response.headers().firstValue("Location").orElseThrow()).getPath());
    }

    private static void assertRefused(HttpResponse<String> response) {
        assertEquals(302, response.statusCode(), response.body());
        URI location = URI.create(response.headers().firstValue("Location").orElseThrow());
        assertEquals("/login", location.getPath());
        assertEquals("error", location.getQuery());
    }

    @Test
    void signsInWithTheCredentialAndStoresItInFormat2() throws Exception {
        LoginClient client = admin();

        assertTrue(client.isLoggedIn());
        assertTrue(storedPassword(LoginClient.ADMIN).startsWith(LoginPasswordEncoder.PREFIX + "$2b$12$"));
        assertRefused(new LoginClient(port).submitLogin(
                LoginClient.ADMIN, LoginCredential.derive(LoginClient.ADMIN, "not the password"), null));
    }

    @Test
    void aFailedAttemptLeavesItsValuesOutOfTheSession() throws Exception {
        LoginClient client = new LoginClient(port);
        String typo = LoginCredential.derive(LoginClient.ADMIN, "test-admin-passwort");

        assertRefused(client.submitLogin(LoginClient.ADMIN, typo, null));
        assertSessionHoldsNone(client.sessionId(), typo);

        client.login();
        assertSessionHoldsNone(client.sessionId(), typo, LoginClient.ADMIN_CREDENTIAL);
    }

    /**
     * Sessions stored by an older server can hold a failed sign-in, with the
     * value it was sent with; the server removes those records when it starts.
     */
    @Test
    void failedSignInsStoredByAnOlderVersionAreRemovedAtStartup() throws Exception {
        LoginClient client = admin();
        String primaryId = jdbc.queryForObject(
                "SELECT PRIMARY_ID FROM SPRING_SESSION WHERE SESSION_ID = ?", String.class, client.sessionId());
        jdbc.update("INSERT INTO SPRING_SESSION_ATTRIBUTES (SESSION_PRIMARY_ID, ATTRIBUTE_NAME, ATTRIBUTE_BYTES) "
                + "VALUES (?, 'SPRING_SECURITY_LAST_EXCEPTION', ?)", primaryId, new byte[] { 1, 2, 3 });

        ((InitializingBean) context.getBean("sessionStorageInitializer")).afterPropertiesSet();

        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM SPRING_SESSION_ATTRIBUTES "
                + "WHERE ATTRIBUTE_NAME = 'SPRING_SECURITY_LAST_EXCEPTION'", Integer.class));
        assertTrue(client.isLoggedIn(), "the session itself was kept");
    }

    @Test
    void anOlderClientIsToldToUpdateAndIsNotSignedIn() throws Exception {
        LoginClient client = new LoginClient(port);
        String csrf = client.openLoginPage();

        HttpResponse<String> response = client.post("/login", "username=" + LoginClient.ADMIN
                + "&password=" + LoginCredential.legacy(LoginClient.ADMIN_PASSWORD)
                + "&_csrf=" + LoginClient.encode(csrf));

        assertEquals(426, response.statusCode());
        assertEquals("ClipCascade-login/2", response.headers().firstValue("Upgrade").orElse(null));
        assertTrue(response.body().contains("Update ClipCascade on this device"), response.body());
        assertFalse(client.isLoggedIn());
    }

    @Test
    void aMalformedFormat2RequestIsRefused() throws Exception {
        LoginClient client = new LoginClient(port);
        String digest = LoginCredential.legacy(LoginClient.ADMIN_PASSWORD);

        assertEquals(400, client.submitLogin(LoginClient.ADMIN, digest, null).statusCode());
        assertEquals(400, client.submitLogin(
                LoginClient.ADMIN, LoginClient.ADMIN_CREDENTIAL.toUpperCase(), null).statusCode());
        assertEquals(400, client.submitLogin(
                LoginClient.ADMIN, LoginClient.ADMIN_CREDENTIAL, "not-a-digest").statusCode());
        assertFalse(client.isLoggedIn());
    }

    @Test
    void aFormat1AccountMovesToFormat2AtItsFirstSignIn() throws Exception {
        String name = "moving-user";
        String password = "an old password of this account";
        String credential = LoginCredential.derive(name, password);
        String digest = LoginCredential.legacy(password);
        createUser(name, password);
        storeInFormat1(name, password);

        LoginClient device = new LoginClient(port);

        HttpResponse<String> asked = device.submitLogin(name, credential, null);
        assertEquals(409, asked.statusCode());
        assertEquals("{\"error\":\"login_upgrade_required\"}", asked.body());
        assertEquals("no-store", asked.headers().firstValue("Cache-Control").orElse(null));
        assertFalse(device.isLoggedIn());

        assertRefused(device.submitLogin(name, credential, LoginCredential.legacy("not the password")));
        assertTrue(LoginPasswordEncoder.isLegacy(storedPassword(name)));

        HttpResponse<String> moved = device.submitLogin(name, credential, digest);
        assertSignedIn(moved);
        assertTrue(device.isLoggedIn());
        assertTrue(storedPassword(name).startsWith(LoginPasswordEncoder.PREFIX));

        // The stored session holds neither value the device sent, nor those of the failed attempts.
        assertSessionHoldsNone(device.sessionId(), digest, credential, LoginCredential.legacy("not the password"));

        // From now on the credential alone signs in, and the old digest is worthless.
        new LoginClient(port).login(name, credential);
        assertRefused(new LoginClient(port).submitLogin(
                name, LoginCredential.derive(name, "not the password"), digest));
        assertTrue(storedPassword(name).startsWith(LoginPasswordEncoder.PREFIX));
        new LoginClient(port).login(name, credential);
    }

    @Test
    void accountsAreCreatedWithFormat2CredentialsOnly() throws Exception {
        LoginClient admin = admin();
        String name = "new-user";
        String password = "a password for the new account";

        for (String refused : List.of(
                LoginCredential.legacy(password),
                LoginCredential.derive(name, password).toUpperCase(),
                password)) {
            HttpResponse<String> response = sendJson(admin, "POST", "/admin/register-user",
                    Map.of("username", name, "password", refused, "role", "USER"));
            assertEquals(400, response.statusCode(), response.body());
        }

        HttpResponse<String> created = sendJson(admin, "POST", "/admin/register-user",
                Map.of("username", name, "password", LoginCredential.derive(name, password), "role", "USER"));
        assertEquals(200, created.statusCode(), created.body());
        assertTrue(storedPassword(name).startsWith(LoginPasswordEncoder.PREFIX));
        new LoginClient(port).login(name, LoginCredential.derive(name, password));
    }

    @Test
    void passwordChangesTakeFormat2CredentialsOnly() throws Exception {
        String name = "changing-user";
        String password = "the first password of this account";
        String credential = LoginCredential.derive(name, password);
        createUser(name, password);

        LoginClient device = new LoginClient(port);
        device.login(name, credential);

        HttpResponse<String> refused = sendJson(device, "PUT", "/update-password", Map.of(
                "currentPassword", credential,
                "newPassword", LoginCredential.legacy("the second password")));
        assertEquals(400, refused.statusCode(), refused.body());

        String newCredential = LoginCredential.derive(name, "the second password");
        HttpResponse<String> changed = sendJson(device, "PUT", "/update-password", Map.of(
                "currentPassword", credential,
                "newPassword", newCredential));
        assertEquals(200, changed.statusCode(), changed.body());
        assertTrue(storedPassword(name).startsWith(LoginPasswordEncoder.PREFIX));
        assertRefused(new LoginClient(port).submitLogin(name, credential, null));
        new LoginClient(port).login(name, newCredential);
    }

    /**
     * A session from before the server update can belong to an account that
     * is still stored in format 1; its password changes only after a sign-in
     * has moved it.
     */
    @Test
    void aFormat1AccountSignsInAgainBeforeChangingItsPassword() throws Exception {
        String name = "waiting-user";
        String password = "the password of the waiting account";
        String credential = LoginCredential.derive(name, password);
        createUser(name, password);

        LoginClient device = new LoginClient(port);
        device.login(name, credential);
        storeInFormat1(name, password);

        HttpResponse<String> response = sendJson(device, "PUT", "/update-password", Map.of(
                "currentPassword", credential,
                "newPassword", LoginCredential.derive(name, "a new password")));
        assertEquals(409, response.statusCode(), response.body());
        assertTrue(LoginPasswordEncoder.isLegacy(storedPassword(name)));
    }

    @Test
    void renamingAnAccountNeedsTheCredentialForTheNewName() throws Exception {
        LoginClient admin = admin();
        String password = "the password of the renamed account";
        createUser("carol", password);

        HttpResponse<String> missing = sendJson(admin, "PUT", "/admin/update-username",
                Map.of("oldUsername", "carol", "newUsername", "carol2"));
        assertEquals(400, missing.statusCode(), missing.body());

        HttpResponse<String> renamed = sendJson(admin, "PUT", "/admin/update-username", Map.of(
                "oldUsername", "carol",
                "newUsername", "carol2",
                "newPassword", LoginCredential.derive("carol2", password)));
        assertEquals(200, renamed.statusCode(), renamed.body());

        new LoginClient(port).login("carol2", LoginCredential.derive("carol2", password));
        assertRefused(new LoginClient(port).submitLogin("carol2", LoginCredential.derive("carol", password), null));
    }

    @Test
    void anAccountMovesOnlyUnderExactlyItsOwnUsername() throws Exception {
        String name = "padded-user";
        String password = "an old password of the padded account";
        createUser(name, password);
        storeInFormat1(name, password);
        String digest = LoginCredential.legacy(password);

        // The login filter trims the username, so " padded-user " finds the account,
        // but a credential derived from the padded name must not replace its password.
        for (String typed : List.of(name + " ", " " + name, name + "\t")) {
            assertRefused(new LoginClient(port).submitLogin(typed, LoginCredential.derive(typed, password), digest));
            assertTrue(LoginPasswordEncoder.isLegacy(storedPassword(name)), typed);
        }

        assertSignedIn(new LoginClient(port).submitLogin(name, LoginCredential.derive(name, password), digest));
        assertTrue(storedPassword(name).startsWith(LoginPasswordEncoder.PREFIX));
    }

    @Test
    void aMoveKeepsAPasswordSetWhileTheSignInWasChecked() throws Exception {
        String name = "reset-user";
        String password = "an old password of the reset account";
        createUser(name, password);
        storeInFormat1(name, password);
        UserDetails checked = userDetailsService.loadUserByUsername(name);

        String newCredential = LoginCredential.derive(name, "the password an administrator set");
        String setMeanwhile = loginPasswordEncoder.encode(newCredential);
        assertEquals(1, jdbc.update("UPDATE users SET password = ? WHERE username = ?", setMeanwhile, name));

        String moving = loginPasswordEncoder.encode(LoginCredential.derive(name, password));
        assertThrows(BadCredentialsException.class, () -> userDetailsService.updatePassword(checked, moving));
        assertEquals(setMeanwhile, storedPassword(name));

        new LoginClient(port).login(name, newCredential);
    }
}
