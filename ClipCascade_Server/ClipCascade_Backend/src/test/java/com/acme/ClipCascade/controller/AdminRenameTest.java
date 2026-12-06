package com.acme.ClipCascade.controller;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;

import java.net.URI;
import java.net.http.HttpResponse;
import java.util.Map;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;
import com.acme.clipcascade.utils.LoginCredential;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * An administrator renaming their own account (docs/LOGIN_FORMAT_2.md): the
 * username salts the credential, so the request carries the credential for the
 * new name, and the current one, as a password change does. The rename cannot
 * be undone at once (the old name stays reserved until its data is cleaned
 * up), so this test has a database of its own.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:admin_rename;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class AdminRenameTest {

    @LocalServerPort
    private int port;

    @Test
    void renamingYourOwnAccountNeedsYourCurrentCredential() throws Exception {
        ObjectMapper json = new ObjectMapper();
        LoginClient admin = new LoginClient(port);
        admin.login();
        String renamedCredential = LoginCredential.derive("root", LoginClient.ADMIN_PASSWORD);

        HttpResponse<String> missing = admin.sendJson("PUT", "/admin/update-username", json.writeValueAsString(Map.of(
                "oldUsername", LoginClient.ADMIN,
                "newUsername", "root",
                "newPassword", renamedCredential)));
        assertEquals(400, missing.statusCode(), missing.body());

        HttpResponse<String> wrong = admin.sendJson("PUT", "/admin/update-username", json.writeValueAsString(Map.of(
                "oldUsername", LoginClient.ADMIN,
                "newUsername", "root",
                "newPassword", renamedCredential,
                "currentPassword", LoginCredential.derive(LoginClient.ADMIN, "not the password"))));
        assertEquals(400, wrong.statusCode(), wrong.body());

        HttpResponse<String> withoutNewCredential = admin.sendJson("PUT", "/admin/update-username",
                json.writeValueAsString(Map.of(
                        "oldUsername", LoginClient.ADMIN,
                        "newUsername", "root",
                        "currentPassword", LoginClient.ADMIN_CREDENTIAL)));
        assertEquals(400, withoutNewCredential.statusCode(), withoutNewCredential.body());

        HttpResponse<String> renamed = admin.sendJson("PUT", "/admin/update-username", json.writeValueAsString(Map.of(
                "oldUsername", LoginClient.ADMIN,
                "newUsername", "root",
                "newPassword", renamedCredential,
                "currentPassword", LoginClient.ADMIN_CREDENTIAL)));
        assertEquals(200, renamed.statusCode(), renamed.body());
        assertFalse(admin.isLoggedIn());

        new LoginClient(port).login("root", renamedCredential);
        HttpResponse<String> oldName = new LoginClient(port).submitLogin(
                LoginClient.ADMIN, LoginClient.ADMIN_CREDENTIAL, null);
        assertEquals("/login", URI.create(oldName.headers().firstValue("Location").orElseThrow()).getPath());
    }
}
