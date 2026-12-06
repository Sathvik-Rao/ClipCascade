package com.acme.ClipCascade.config;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.test.util.ReflectionTestUtils;

import com.acme.clipcascade.ClipCascadeApplication;
import com.acme.clipcascade.config.ClipCascadeProperties;

/**
 * An H2 file database is only as protected as CC_SERVER_DB_PASSWORD, so the
 * server must not start on a value that is missing, malformed, copied from an
 * example file, or publicly known.
 */
class DatabasePasswordGuardTest {

    // The value upstream ClipCascade shipped as its built-in default.
    private static final String UPSTREAM_DEFAULT = "QjuGlhE3uwylBBANMkX1 o2MdEoFgbU5XkFvTftky";

    @TempDir
    Path directory;

    private String cipherUrl() {
        return "jdbc:h2:file:" + directory.resolve("clipcascade") + ";CIPHER=AES;MODE=PostgreSQL";
    }

    private static ClipCascadeProperties properties(String url, String password) {
        ClipCascadeProperties properties = new ClipCascadeProperties();
        ReflectionTestUtils.setField(properties, "allowedOrigins", "http://localhost:8080");
        ReflectionTestUtils.setField(properties, "serverDbDriver", "org.h2.Driver");
        ReflectionTestUtils.setField(properties, "serverDbUrl", url);
        ReflectionTestUtils.setField(properties, "serverDbPassword", password);
        return properties;
    }

    private static void validate(ClipCascadeProperties properties) {
        ReflectionTestUtils.invokeMethod(properties, "validateRequiredSecrets");
    }

    private String refusal(String password) {
        IllegalStateException error = assertThrows(IllegalStateException.class,
                () -> validate(properties(cipherUrl(), password)),
                () -> "accepted: '" + password + "'");
        // Every refusal must say what to set.
        assertTrue(error.getMessage().contains("CC_SERVER_DB_PASSWORD"), error.getMessage());
        assertTrue(error.getMessage().contains("two passwords"), error.getMessage());
        return error.getMessage();
    }

    @ParameterizedTest
    @ValueSource(strings = {
            "f3b1c2d4e5a60718293a4b5c 9d8e7f6a5b4c3d2e1f0a9b8c",
            "correct-horse-battery staple-and-more",
            // H2 keeps everything after the first space as the user password.
            "file-part user part with spaces",
            // Real passwords may contain these characters.
            "a<b>c d<e>f",
            "dummy-file dummy-user" })
    void ordinaryTwoPartPasswordsAreAccepted(String password) {
        assertDoesNotThrow(() -> validate(properties(cipherUrl(), password)));
    }

    @Test
    void missingPasswordIsRefused() {
        assertTrue(refusal("").contains("not set"));
        assertTrue(refusal("   ").contains("not set"));
        IllegalStateException error = assertThrows(IllegalStateException.class,
                () -> validate(properties(cipherUrl(), null)));
        assertTrue(error.getMessage().contains("not set"));
    }

    @ParameterizedTest
    @ValueSource(strings = { "only-one-password", "trailing-space ", " leading-space", "file   " })
    void cipherDatabaseNeedsAFileAndAUserPassword(String password) {
        assertTrue(refusal(password).contains("separated by one space"));
    }

    @ParameterizedTest
    @ValueSource(strings = {
            // The shipped example files and the compose error hint.
            "<file-password> <user-password>",
            "<file password> <user password>",
            "<filePassword> <userPassword>",
            "replace-file-password replace-user-password",
            "Replace-File-Password real-user-password",
            "real-file-password replace_me",
            "changeme changeme",
            "ChangeMe real-user-password",
            "real-file-password change-me",
            "example example",
            "placeholder placeholder" })
    void placeholdersAreRefused(String password) {
        assertTrue(refusal(password).contains("placeholder"));
    }

    @Test
    void upstreamDefaultIsRefusedForANewDatabase() {
        String message = refusal(UPSTREAM_DEFAULT);
        assertTrue(message.contains("public"), message);
        assertTrue(message.contains(directory.resolve("clipcascade.mv.db").toString()), message);
    }

    @Test
    void upstreamDefaultOpensAnExistingDatabase() throws Exception {
        Files.createFile(directory.resolve("clipcascade.mv.db"));
        assertDoesNotThrow(() -> validate(properties(cipherUrl(), UPSTREAM_DEFAULT)));
    }

    @Test
    void upstreamDefaultIsRefusedWhenTheDatabaseFileCannotBeLocated() {
        // A remote H2 server: nothing on this machine shows the database exists.
        assertThrows(IllegalStateException.class, () -> validate(
                properties("jdbc:h2:tcp://db/clipcascade;CIPHER=AES", UPSTREAM_DEFAULT)));
    }

    @Test
    void databaseFileIsFoundForEveryLocalUrlForm() throws Exception {
        Files.createFile(directory.resolve("clipcascade.mv.db"));
        String path = directory.resolve("clipcascade").toString();
        for (String url : new String[] {
                "jdbc:h2:file:" + path + ";CIPHER=AES",
                "jdbc:h2:" + path + ";CIPHER=AES",
                "JDBC:H2:FILE:" + path + ";cipher=aes" }) {
            assertDoesNotThrow(() -> validate(properties(url, UPSTREAM_DEFAULT)), url);
        }
    }

    @Test
    void withoutCipherOnePasswordIsEnoughButPlaceholdersStillFail() {
        String url = "jdbc:h2:file:" + directory.resolve("plain");
        assertDoesNotThrow(() -> validate(properties(url, "one-long-user-password")));
        assertThrows(IllegalStateException.class, () -> validate(properties(url, "changeme")));
        assertThrows(IllegalStateException.class, () -> validate(properties(url, "")));
    }

    @Test
    void otherDatabasesAreNotSubjectToTheH2Rules() {
        ClipCascadeProperties postgres = properties("jdbc:postgresql://db/clipcascade", "single");
        ReflectionTestUtils.setField(postgres, "serverDbDriver", "org.postgresql.Driver");
        assertDoesNotThrow(() -> validate(postgres));
        assertDoesNotThrow(() -> validate(properties("jdbc:h2:mem:test", "")));
    }

    // --- the same rules on a real startup ---

    private ConfigurableApplicationContext start(String password) {
        return new SpringApplicationBuilder(ClipCascadeApplication.class)
                .web(WebApplicationType.SERVLET)
                .properties(
                        "CC_PORT=0",
                        "CC_SERVER_DB_URL=" + cipherUrl(),
                        "CC_SERVER_DB_PASSWORD=" + password,
                        "CC_INITIAL_ADMIN_PASSWORD=test-admin-password",
                        "logging.file.name=" + directory.resolve("clipcascade.log"),
                        "spring.main.banner-mode=off")
                .run();
    }

    private static Throwable rootCause(Throwable error) {
        Throwable cause = error;
        while (cause.getCause() != null && cause.getCause() != cause) {
            cause = cause.getCause();
        }
        return cause;
    }

    @Test
    void startupRefusesTheUpstreamDefaultBeforeCreatingADatabase() {
        Throwable error = assertThrows(Throwable.class, () -> start(UPSTREAM_DEFAULT).close());

        assertTrue(rootCause(error).getMessage().contains("upstream ClipCascade shipped"),
                rootCause(error).toString());
        // The check must run before the first connection, which is what
        // creates the file: otherwise a second start would find a database
        // and accept the public password.
        assertFalse(Files.exists(directory.resolve("clipcascade.mv.db")));
    }

    @Test
    void startupOpensADatabaseCreatedWithTheUpstreamDefault() throws Exception {
        // What an upstream server leaves behind: an encrypted database owned
        // by the default user, created with the built-in password.
        try (Connection connection = DriverManager.getConnection(
                cipherUrl(), "clipcascade", UPSTREAM_DEFAULT)) {
            connection.createStatement().execute("CREATE TABLE marker (id INT)");
        }
        assertTrue(Files.exists(directory.resolve("clipcascade.mv.db")));

        try (ConfigurableApplicationContext context = start(UPSTREAM_DEFAULT)) {
            assertTrue(context.isRunning());
        }
    }

    @Test
    void startupCreatesANewDatabaseWithAChosenPassword() {
        try (ConfigurableApplicationContext context = start("chosen-file-password chosen-user-password")) {
            assertTrue(context.isRunning());
        }
        assertTrue(Files.exists(directory.resolve("clipcascade.mv.db")));
    }
}
