package com.acme.ClipCascade.support;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.WebSocketHttpHeaders;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.client.standard.StandardWebSocketClient;
import org.springframework.web.socket.handler.AbstractWebSocketHandler;

import com.acme.clipcascade.utils.LoginCredential;

/**
 * A minimal native client for tests that must cross the real server: it logs
 * in over HTTP the way the desktop and mobile clients do, keeps the session
 * cookie, and opens the clipboard WebSocket with it.
 */
public class LoginClient {

    public static final String ADMIN = "admin";
    public static final String ADMIN_PASSWORD = "test-admin-password";
    /** The format 2 credential of ADMIN / ADMIN_PASSWORD (docs/LOGIN_FORMAT_2.md). */
    public static final String ADMIN_CREDENTIAL =
            "ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49";

    private static final Pattern CSRF = Pattern.compile("name=\"_csrf\"[^>]*value=\"([^\"]+)\"");
    private static final Pattern LOGIN_FORMAT = Pattern.compile(
            "name=\"login_format\"[^>]*value=\"([^\"]+)\"");
    private static final Pattern COOKIE = Pattern.compile("JSESSIONID=([^;]+)");

    private final HttpClient http = HttpClient.newBuilder()
            .followRedirects(HttpClient.Redirect.NEVER).build();
    private final int port;
    private String sessionId;

    public LoginClient(int port) {
        this.port = port;
    }

    /** The current value of the session cookie, which is the session id. */
    public String sessionId() {
        return sessionId;
    }

    private HttpRequest.Builder request(String path) {
        HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create("http://localhost:" + port + path));
        if (sessionId != null) {
            builder.header("Cookie", "JSESSIONID=" + sessionId);
        }
        return builder;
    }

    private HttpResponse<String> send(HttpRequest request) throws Exception {
        HttpResponse<String> response = http.send(request, HttpResponse.BodyHandlers.ofString());
        for (String cookie : response.headers().allValues("Set-Cookie")) {
            Matcher matcher = COOKIE.matcher(cookie);
            if (matcher.find()) {
                sessionId = matcher.group(1);
            }
        }
        return response;
    }

    public HttpResponse<String> get(String path) throws Exception {
        return send(request(path).GET().build());
    }

    /** Loads the login page, which creates a session for its CSRF token. */
    public String openLoginPage() throws Exception {
        HttpResponse<String> page = get("/login");
        assertEquals(200, page.statusCode());
        Matcher format = LOGIN_FORMAT.matcher(page.body());
        if (!format.find() || !LoginCredential.FORMAT.equals(format.group(1))) {
            throw new AssertionError("the login page does not announce sign-in format 2");
        }
        Matcher matcher = CSRF.matcher(page.body());
        if (!matcher.find()) {
            throw new AssertionError("no CSRF token on the login page");
        }
        assertNotNull(sessionId, "the login page did not set a session cookie");
        return matcher.group(1);
    }

    public HttpResponse<String> post(String path, String form) throws Exception {
        return send(request(path)
                .header("Content-Type", "application/x-www-form-urlencoded")
                .POST(HttpRequest.BodyPublishers.ofString(form)).build());
    }

    /** Sends JSON with the session's CSRF token, the way the web pages call the API. */
    public HttpResponse<String> sendJson(String method, String path, String json) throws Exception {
        String csrf = openLoginPage();
        return send(request(path)
                .header("Content-Type", "application/json")
                .header("X-CSRF-TOKEN", csrf)
                .method(method, HttpRequest.BodyPublishers.ofString(json)).build());
    }

    public static String encode(String value) {
        return URLEncoder.encode(value, StandardCharsets.UTF_8);
    }

    /** Logs in as the administrator created at first start. */
    public void login() throws Exception {
        login(ADMIN, ADMIN_CREDENTIAL);
    }

    /** Logs in with sign-in format 2: the credential, never the password. */
    public void login(String username, String credential) throws Exception {
        HttpResponse<String> response = submitLogin(username, credential, null);
        assertEquals(302, response.statusCode(), response.body());
        assertEquals("/", URI.create(response.headers().firstValue("Location").orElseThrow()).getPath(),
                "login was refused");
    }

    /** One sign-in request in format 2, with the format 1 proof when legacyPassword is set. */
    public HttpResponse<String> submitLogin(String username, String credential, String legacyPassword)
            throws Exception {
        String csrf = openLoginPage();
        String form = "username=" + encode(username) + "&password=" + encode(credential)
                + "&login_format=" + LoginCredential.FORMAT + "&_csrf=" + encode(csrf);
        if (legacyPassword != null) {
            form += "&legacy_password=" + encode(legacyPassword);
        }
        return post("/login", form);
    }

    public void logout() throws Exception {
        String csrf = openLoginPage();
        assertEquals(302, post("/logout", "_csrf=" + encode(csrf)).statusCode());
    }

    /** Whether the session cookie still belongs to a logged-in session. */
    public boolean isLoggedIn() throws Exception {
        return get("/validate-session").statusCode() == 200;
    }

    /** An open WebSocket and the status it is eventually closed with. */
    public record Socket(WebSocketSession session, CompletableFuture<CloseStatus> closed) {

        public boolean isOpen() {
            return session.isOpen() && !closed.isDone();
        }

        public CloseStatus awaitClose(long seconds) throws Exception {
            return closed.get(seconds, TimeUnit.SECONDS);
        }
    }

    /** Opens a WebSocket with the session cookie, as a logged-in client does. */
    public Socket openSocket(String path) throws Exception {
        CompletableFuture<CloseStatus> closed = new CompletableFuture<>();
        WebSocketHttpHeaders headers = new WebSocketHttpHeaders();
        headers.add("Cookie", "JSESSIONID=" + sessionId);
        WebSocketSession session = new StandardWebSocketClient().execute(new AbstractWebSocketHandler() {
            @Override
            public void afterConnectionClosed(WebSocketSession closedSession, CloseStatus status) {
                closed.complete(status);
            }
        }, headers, URI.create("ws://localhost:" + port + path)).get(10, TimeUnit.SECONDS);
        return new Socket(session, closed);
    }
}
