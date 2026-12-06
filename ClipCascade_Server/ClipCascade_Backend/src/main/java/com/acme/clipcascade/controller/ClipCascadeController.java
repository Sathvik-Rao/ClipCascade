package com.acme.clipcascade.controller;

import java.io.IOException;
import java.security.Principal;
import java.util.Collections;
import java.awt.image.BufferedImage;
import java.util.HashMap;
import java.util.Map;

import javax.imageio.ImageIO;

import org.springframework.http.ResponseEntity;
import org.springframework.http.HttpStatus;
import org.springframework.messaging.handler.annotation.MessageMapping;
import org.springframework.messaging.simp.SimpMessageHeaderAccessor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.GrantedAuthority;
import org.springframework.security.core.annotation.AuthenticationPrincipal;

import org.springframework.security.web.csrf.CsrfToken;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;

import com.acme.clipcascade.config.ClipCascadeProperties;
import com.acme.clipcascade.constants.RoleConstants;
import com.acme.clipcascade.constants.ServerConstants;
import com.acme.clipcascade.model.ClipboardData;
import com.acme.clipcascade.model.UserPrincipal;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.service.BruteForceProtectionService;
import com.acme.clipcascade.service.CaptchaService;
import com.acme.clipcascade.service.DonationService;
import com.acme.clipcascade.service.FacadeUserService;
import com.acme.clipcascade.service.SessionService;
import com.acme.clipcascade.service.UserInfoService;
import com.acme.clipcascade.service.UserService;
import com.acme.clipcascade.service.OnlineUsersService;
import com.acme.clipcascade.service.P2SDeliveryService;
import com.acme.clipcascade.service.WebSocketStatsService;
import com.acme.clipcascade.utils.ResponseEntityUtil;
import com.acme.clipcascade.utils.LoginCredential;
import com.acme.clipcascade.utils.TimeUtility;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;

import jakarta.annotation.Nullable;
import jakarta.annotation.PostConstruct;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpSession;
import jakarta.transaction.Transactional;

import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.ResponseBody;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.bind.annotation.PutMapping;

@Controller
public class ClipCascadeController {
    private static final int OUTBOUND_CONNECT_TIMEOUT_MS = 3000;
    private static final int OUTBOUND_READ_TIMEOUT_MS = 5000;
    static final String OWN_PASSWORD_VIA_ADMIN_ROUTE =
            "Use /update-password to change your own password; it requires the current password";
    // A session opened before the server moved to sign-in format 2 can still
    // belong to an account whose stored password is format 1. Such a password
    // cannot be checked against a format 2 credential (docs/LOGIN_FORMAT_2.md).
    static final String SIGN_IN_AGAIN_FIRST =
            "Sign out and sign in again first: that moves your account to the new sign-in format.";
    static final String RENAME_NEEDS_PASSWORD =
            "Renaming an account needs a password for the new username";
    static final String WRONG_CURRENT_PASSWORD = "Current password is incorrect";

    private final ClipCascadeProperties clipCascadeProperties;
    private final UserService userService;
    private final UserInfoService userInfoService;
    private final SessionService sessionService;
    private final FacadeUserService facadeUserService;
    private final P2SDeliveryService p2sDelivery;
    private final CaptchaService captchaService;
    private final BruteForceProtectionService bruteForceProtectionService;
    private final WebSocketStatsService webSocketStatsService;
    private final OnlineUsersService onlineUsersService;
    private final DonationService donationService;

    public ClipCascadeController(
            ClipCascadeProperties clipCascadeProperties,
            FacadeUserService facadeUserService,
            UserService userService,
            @Nullable P2SDeliveryService p2sDelivery,
            CaptchaService captchaService,
            UserInfoService userInfoService,
            SessionService sessionService,
            BruteForceProtectionService bruteForceProtectionService,
            WebSocketStatsService webSocketStatsService,
            OnlineUsersService onlineUsersService,
            DonationService donationService) {

        this.clipCascadeProperties = clipCascadeProperties;
        this.facadeUserService = facadeUserService;
        this.userService = userService;
        this.p2sDelivery = p2sDelivery;
        this.captchaService = captchaService;
        this.userInfoService = userInfoService;
        this.sessionService = sessionService;
        this.bruteForceProtectionService = bruteForceProtectionService;
        this.webSocketStatsService = webSocketStatsService;
        this.onlineUsersService = onlineUsersService;
        this.donationService = donationService;
    }

    @PostConstruct
    @Transactional
    public void initializeDatabase() {
        // insert default admin user if table is empty
        facadeUserService.insertDefaultAdminUserIfEmpty();

        // make sure only one admin user exists
        Users adminUser = userService.verifyAdminExistence();

        // delete inactive users except admin
        facadeUserService.deleteInactiveUsers(sessionService, Collections.singleton(adminUser));

        // delete users which are marked for deletion
        userInfoService.purgeDeletedUsers();

        // initialize donation url
        donationService.initializeDonationUrl();
    }

    @GetMapping("/login")
    public String login(Model model) {
        model.addAttribute("signupEnabled", clipCascadeProperties.isSignupEnabled());
        model.addAttribute("donationsEnabled", clipCascadeProperties.isDonationsEnabled());
        return "login"; // login.html
    }

    @GetMapping("/signup")
    public String signup() {
        if (clipCascadeProperties.isSignupEnabled()) {
            return "signup"; // signup.html
        } else {
            return "redirect:/"; // Redirect to the home page
        }
    }

    @GetMapping("/help")
    public String help() {
        return "redirect:" + ServerConstants.HELP_URL;
    }

    @GetMapping("/donate")
    public String donate() {
        if (clipCascadeProperties.isDonationsEnabled()) {
            return "redirect:" + donationService.getDonationUrl();
        } else {
            return "redirect:/";
        }
    }

    @GetMapping("/logout")
    public String logout() {
        return "logout"; // logout.html
    }

    @GetMapping("/admin/advance")
    public String advance(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {
        return userPrincipal.isAdmin() ? "redirect:/#advanced" : "redirect:/";
    }

    @GetMapping("/admin/advance/fragment")
    public String advanceFragment(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            Model model) {
        if (!userPrincipal.isAdmin()) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN);
        }
        model.addAttribute("envVariables", clipCascadeProperties);
        return "advance :: tools";
    }

    /**
     * Handles private messages sent to specific users over WebSocket.
     *
     * Clients send messages to "/app/cliptext" (application-level destination).
     * The server sends responses to "/user/{sessionId}/queue/cliptext"
     * (user-specific queue).
     */
    @MessageMapping("/cliptext")
    public void sendPrivateMessage(
            Principal principal,
            ClipboardData clipboardData,
            SimpMessageHeaderAccessor headers) {

        if (clipCascadeProperties.isP2pEnabled()) {
            return;
        }

        // Extract the custom UserPrincipal object from the Principal
        UserPrincipal userPrincipal = (UserPrincipal) ((UsernamePasswordAuthenticationToken) principal)
                .getPrincipal();

        // Prepare a message object with the received payload, type and metadata
        // Default type is "text" if none is specified
        ClipboardData messageToSend = new ClipboardData(
                clipboardData.getPayload(),
                (clipboardData.getType() == null) ? "text" : clipboardData.getType(),
                clipboardData.getMetadata());

        p2sDelivery.send(userPrincipal.getUsername(), messageToSend, headers);
    }

    @GetMapping("/captcha")
    public void getCaptcha(
            HttpServletResponse response,
            HttpSession session) throws IOException {

        if (!clipCascadeProperties.isSignupEnabled())
            return;

        // Generate captcha and store answer in session
        BufferedImage captchaImage = captchaService.generateCaptcha(
                200,
                50,
                5,
                6,
                session,
                ServerConstants.CAPTCHA_SESSION_ID,
                ServerConstants.CAPTCHA_CASE_SENSITIVE);

        // Set the response headers
        response.setContentType("image/png");

        // Write the image to the response output stream
        ImageIO.write(captchaImage, "PNG", response.getOutputStream());
    }

    @GetMapping("/health")
    public ResponseEntity<String> health() {
        return ResponseEntityUtil.executeWithResponse(() -> "OK");
    }

    @GetMapping("/ping")
    public ResponseEntity<?> ping() {
        return ResponseEntityUtil.executeWithResponse(() -> "pong");
    }

    @GetMapping("/donation-status")
    public ResponseEntity<?> getDonationStatus() {
        return ResponseEntityUtil.executeWithResponse(() -> {
            if (clipCascadeProperties.isDonationsEnabled()) {
                return Collections.singletonMap("enabled", true);
            } else {
                return Collections.singletonMap("enabled", false);
            }
        });
    }

    @GetMapping("/server-mode")
    public ResponseEntity<?> serverMode() {
        return ResponseEntityUtil.executeWithResponse(() -> {
            if (clipCascadeProperties.isP2pEnabled()) {
                return Collections.singletonMap("mode", "P2P");
            } else {
                return Collections.singletonMap("mode", "P2S");
            }
        });
    }

    @GetMapping("/stun-url")
    public ResponseEntity<?> getStunUrl() {
        return ResponseEntityUtil.executeWithResponse(() -> {
            if (clipCascadeProperties.isP2pEnabled()) {
                return Collections.singletonMap("url", clipCascadeProperties.getP2pStunUrl());
            } else {
                return Collections.singletonMap("url", "");
            }
        });
    }

    @GetMapping("/csrf-token")
    public ResponseEntity<?> getCsrfToken(HttpServletRequest request) {
        // Get the CSRF token from the request
        return ResponseEntityUtil.executeWithResponse(
                () -> (CsrfToken) request.getAttribute("_csrf"));
    }

    @GetMapping("/max-size")
    public ResponseEntity<?> getMaxSizeAllowed() {
        return ResponseEntityUtil.executeWithResponse(
                () -> Collections.singletonMap("maxsize",
                        clipCascadeProperties.getMaxMessageSizeInBytes()));
    }

    @GetMapping("/max-message-size")
    public ResponseEntity<?> getMaxMessageSizeLimit() {
        return ResponseEntityUtil.executeWithResponse(
                () -> Collections.singletonMap("maxmessagesize",
                        clipCascadeProperties.getMaxMessageSizeInMiB()));
    }

    @GetMapping("/whoami")
    public ResponseEntity<?> whoami(@AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.executeWithResponse(() -> {
            Map<String, String> response = new HashMap<>();
            response.put("username", userPrincipal.getUsername());
            response.put("role", userPrincipal
                    .getAuthorities()
                    .stream()
                    .findFirst()
                    .map(GrantedAuthority::getAuthority)
                    .orElse(""));
            return response;
        });
    }

    @GetMapping("/admin/default-password-status")
    public ResponseEntity<?> defaultPasswordStatus(
            @AuthenticationPrincipal UserPrincipal userPrincipal, HttpSession session) {
        if (!userPrincipal.isAdmin()) {
            return ResponseEntity.status(403).build();
        }

        boolean usingDefaultPassword = userService.usesDefaultAdminPassword(userPrincipal.getUsername());
        boolean showPrompt = usingDefaultPassword
                && session.getAttribute(ServerConstants.DEFAULT_PASSWORD_PROMPT_SHOWN) == null;
        if (showPrompt) {
            session.setAttribute(ServerConstants.DEFAULT_PASSWORD_PROMPT_SHOWN, true);
        }
        return ResponseEntity.ok().header("Cache-Control", "no-store")
                .body(Map.of("usingDefaultPassword", usingDefaultPassword, "showPrompt", showPrompt));
    }

    @GetMapping("/validate-session")
    public ResponseEntity<?> validateSession() {
        return ResponseEntityUtil.executeWithResponse(() -> "OK");
    }

    @GetMapping("/server-version")
    public ResponseEntity<?> getServerVersion() {
        return ResponseEntityUtil.executeWithResponse(
                () -> Collections.singletonMap("version", ServerConstants.APP_VERSION));
    }

    @GetMapping("/admin/server-version")
    public ResponseEntity<?> getServerVersion(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                this::getServerVersion,
                "Forbidden");
    }

    @GetMapping("/admin/latest-server-version")
    public ResponseEntity<?> getLatestServerVersion(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                this::getLatestServerVersion,
                "Forbidden");
    }

    private RestTemplate restTemplateWithTimeouts() {
        SimpleClientHttpRequestFactory requestFactory = new SimpleClientHttpRequestFactory();
        requestFactory.setConnectTimeout(OUTBOUND_CONNECT_TIMEOUT_MS);
        requestFactory.setReadTimeout(OUTBOUND_READ_TIMEOUT_MS);
        return new RestTemplate(requestFactory);
    }

    // Any signed-in user can ask for this and the dashboard does on every load,
    // so one upstream fetch is shared for a while instead of one per request.
    private static final long LATEST_VERSION_CACHE_MS = 60 * 60 * 1000L;
    private final Object latestVersionLock = new Object();
    private volatile Map<?, ?> latestVersionCache;
    private volatile long latestVersionFetchedAt;
    private static final long LATEST_VERSION_RETRY_MS = 5 * 60 * 1000L;
    private volatile long latestVersionFailedAt;

    @GetMapping("/latest-server-version")
    public ResponseEntity<?> getLatestServerVersion() {
        return ResponseEntityUtil.executeWithResponse(() -> {
            if (!clipCascadeProperties.isUpdateCheckEnabled()) {
                return Collections.singletonMap("server", ServerConstants.APP_VERSION);
            }
            return cachedLatestVersion();
        });
    }

    private Map<?, ?> cachedLatestVersion() {
        Map<?, ?> cached = latestVersionCache;
        if (cached != null && System.currentTimeMillis() - latestVersionFetchedAt < LATEST_VERSION_CACHE_MS) {
            return cached;
        }
        synchronized (latestVersionLock) {
            if (latestVersionCache != null
                    && System.currentTimeMillis() - latestVersionFetchedAt < LATEST_VERSION_CACHE_MS) {
                return latestVersionCache;
            }
            if (System.currentTimeMillis() - latestVersionFailedAt < LATEST_VERSION_RETRY_MS) {
                throw new IllegalStateException("Latest version lookup failed recently");
            }
            try {
                String versionJson = restTemplateWithTimeouts().getForObject(
                        ServerConstants.VERSION_URL, String.class);
                Map<?, ?> fetched = new ObjectMapper().readValue(versionJson, Map.class);
                latestVersionCache = fetched;
                latestVersionFetchedAt = System.currentTimeMillis();
                return fetched;
            } catch (Exception e) {
                latestVersionFailedAt = System.currentTimeMillis();
                throw new RuntimeException(e);
            }
        }
    }

    @GetMapping("/admin/websocket-stats")
    public ResponseEntity<?> getWebSocketStats(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil
                        .executeWithResponse(() -> webSocketStatsService.getWebSocketStats()),
                "Forbidden");
    }

    @GetMapping("/admin/online-users")
    public ResponseEntity<?> getOnlineUsers(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil
                        .executeWithResponse(() -> onlineUsersService.getOnlineUsers()),
                "Forbidden");
    }

    @GetMapping("/admin/all-users")
    public ResponseEntity<?> getAllUsers(@AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(() -> userService.getAllUsers()),
                "Forbidden");
    }

    @GetMapping("/admin/users")
    public ResponseEntity<?> getUsers(@AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil
                        .executeWithResponse(() -> userService.getUsers(RoleConstants.USER)),
                "Forbidden");
    }

    @GetMapping("/admin/user-details")
    public ResponseEntity<?> getUserDetails(@AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> userInfoService.getAllUserDetails()),
                "Forbidden");
    }

    @GetMapping("/admin/user-details/page")
    public ResponseEntity<?> getUserDetailsPage(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "10") int size,
            @RequestParam(required = false) String sort,
            @RequestParam(required = false) String direction,
            @RequestParam(required = false) String search) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> facadeUserService.getUserDetailsPage(
                                page, size, sort, direction, search)),
                "Forbidden");
    }

    @GetMapping("/admin/online-users/page")
    public ResponseEntity<?> getOnlineUsersPage(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "10") int size,
            @RequestParam(required = false) String sort,
            @RequestParam(required = false) String direction,
            @RequestParam(required = false) String search) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> onlineUsersService.getOnlineUsersPage(
                                page, size, sort, direction, search)),
                "Forbidden");
    }

    @GetMapping("/admin/bfa-snapshot/page")
    public ResponseEntity<?> getBfaSnapshotPage(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "10") int size,
            @RequestParam(required = false) String sort,
            @RequestParam(required = false) String direction,
            @RequestParam(required = false) String search) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> bruteForceProtectionService.getTrackerPage(
                                page, size, sort, direction, search)),
                "Forbidden");
    }

    @GetMapping("/admin/users/page")
    public ResponseEntity<?> getUsersPage(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestParam(defaultValue = "0") int page,
            @RequestParam(defaultValue = "10") int size,
            @RequestParam(required = false) String sort,
            @RequestParam(required = false) String direction,
            @RequestParam(required = false) String search) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> userService.getUsersPage(
                                RoleConstants.USER, page, size, sort, direction, search)),
                "Forbidden");
    }

    @GetMapping("/admin/bfa-snapshot-file")
    @ResponseBody
    public byte[] getBfaSnapshotFile(
            @AuthenticationPrincipal UserPrincipal userPrincipal) throws JsonProcessingException {

        if (!userPrincipal.isAdmin()) {
            return null;
        }

        return bruteForceProtectionService.getTrackerFile();
    }

    @GetMapping("/admin/bfa-snapshot")
    public ResponseEntity<?> getBfaSnapshot(@AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> bruteForceProtectionService.getTracker()),
                "Forbidden");
    }

    @GetMapping("/admin/server-time")
    public ResponseEntity<?> getServerTime(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.executeWithResponse(
                        () -> "Epoch time: " + TimeUtility.getCurrentTimeInSeconds()),
                "Forbidden");
    }

    @PostMapping("/signup")
    @Transactional
    public ResponseEntity<String> signup(
            HttpSession session,
            String username,
            String password,
            String captchaInput) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                clipCascadeProperties.isSignupEnabled(),
                () ->

                ResponseEntityUtil.conditionalExecuteOrError(
                        captchaService.validateCaptcha(
                                captchaInput,
                                ServerConstants.CAPTCHA_CASE_SENSITIVE,
                                session,
                                ServerConstants.CAPTCHA_SESSION_ID),
                        () ->

                        ResponseEntityUtil.buildResponse(
                                facadeUserService.registerUser(
                                        new Users(
                                                username,
                                                password,
                                                RoleConstants.USER)) != null,
                                "User registered successfully",
                                "Invalid user or password")

                        ,
                        "Captcha validation failed")

                ,
                "Signup is disabled");
    }

    @DeleteMapping("/admin/delete-user")
    @Transactional
    public ResponseEntity<String> deleteUser(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.conditionalExecuteOrError(
                        userService.isNonAdminUser(payload.get("username")),
                        () -> ResponseEntityUtil.buildResponse(
                                facadeUserService.deleteUser(payload.get("username"),
                                        sessionService),
                                "User deleted successfully",
                                "Invalid user or deletion failed"),
                        "admin user cannot be deleted"),
                "Forbidden");
    }

    @DeleteMapping("/admin/logout-all-sessions")
    public ResponseEntity<String> logoutAllUserSessions(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {
        if (!userPrincipal.isAdmin()) {
            return ResponseEntity.status(403).body("Forbidden");
        }
        return ResponseEntityUtil.executeWithResponse(sessionService::logoutAllUsers);
    }

    @DeleteMapping("/admin/logout-user-session")
    public ResponseEntity<String> logoutUserSession(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        if (!userPrincipal.isAdmin()) {
            return ResponseEntity.status(403).body("Forbidden");
        }
        return ResponseEntityUtil.executeWithResponse(
                () -> sessionService.logoutAllSessions(payload.get("username")));
    }

    @DeleteMapping("/logout-session")
    public ResponseEntity<String> logoutSession(
            @AuthenticationPrincipal UserPrincipal userPrincipal) {

        return ResponseEntityUtil.executeWithResponse(
                () -> sessionService.logoutAllSessions(userPrincipal.getUsername()));
    }

    @PutMapping("/admin/toggle-user-status")
    @Transactional
    public ResponseEntity<String> toggleUserStatus(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> {
                    boolean enabled = Boolean.parseBoolean(payload.get("enabled"));
                    return ResponseEntityUtil.buildResponse(
                            facadeUserService.updateUserStatus(
                                    payload.get("username"),
                                    enabled,
                                    sessionService) != null,
                            enabled ? "User enabled successfully"
                                    : "User disabled successfully",
                            "Invalid user or operation failed");
                },
                "Forbidden");
    }

    @PostMapping("/admin/register-user")
    @Transactional
    public ResponseEntity<String> registerNewUser(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Users user) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.conditionalExecuteOrError(
                        !user.getRole().equals(RoleConstants.ADMIN),
                        () -> ResponseEntityUtil.buildResponse(
                                facadeUserService.registerUser(user) != null,
                                "User registered successfully",
                                "User already exists or invalid user"),
                        "Role must be user"),
                "Forbidden");
    }

    @PutMapping("/update-password")
    @Transactional
    public ResponseEntity<String> updatePassword(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        if (userService.hasLegacyPassword(userPrincipal.getUsername())) {
            return ResponseEntity.status(HttpStatus.CONFLICT).body(SIGN_IN_AGAIN_FIRST);
        }
        return ResponseEntityUtil.buildResponse(
                facadeUserService.updateOwnPassword(
                        userPrincipal.getUsername(),
                        payload.get("currentPassword"),
                        payload.get("newPassword"),
                        sessionService) != null,
                "Password updated successfully",
                "Invalid user or password");
    }

    @PutMapping("/admin/update-user-password")
    @Transactional
    public ResponseEntity<String> updateUserPassword(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        // This route takes no current password. Letting it target the caller
        // would let a stolen admin session replace the admin password without
        // knowing it, so the admin's own password changes only through
        // /update-password, which verifies the current one.
        String target = payload.get("username");
        boolean ownAccount = target != null
                && target.equalsIgnoreCase(userPrincipal.getUsername());

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.conditionalExecuteOrError(
                        !ownAccount,
                        () -> ResponseEntityUtil.buildResponse(
                                facadeUserService.updatePassword(
                                        target,
                                        payload.get("newPassword"),
                                        sessionService) != null,
                                "Password updated successfully",
                                "Invalid user or password"),
                        OWN_PASSWORD_VIA_ADMIN_ROUTE),
                "Forbidden");
    }

    /**
     * Renames an account. The username salts the sign-in credential, so the
     * request carries newPassword, the credential for the new username. For the
     * caller's own account it also carries currentPassword, the credential for
     * the old username, as /update-password does: a stolen admin session must
     * not be able to replace the admin's password by renaming the account.
     */
    @PutMapping("/admin/update-username")
    @Transactional
    public ResponseEntity<String> updateUsername(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        if (!userPrincipal.isAdmin()) {
            return ResponseEntity.status(HttpStatus.FORBIDDEN).body("Forbidden");
        }
        String oldUsername = payload.get("oldUsername");
        String newCredential = payload.get("newPassword");
        if (!LoginCredential.isCredential(newCredential)) {
            return ResponseEntity.badRequest().body(RENAME_NEEDS_PASSWORD);
        }
        boolean ownAccount = oldUsername != null
                && oldUsername.equalsIgnoreCase(userPrincipal.getUsername());
        if (ownAccount) {
            if (userService.hasLegacyPassword(userPrincipal.getUsername())) {
                return ResponseEntity.status(HttpStatus.CONFLICT).body(SIGN_IN_AGAIN_FIRST);
            }
            if (!userService.passwordMatches(userPrincipal.getUsername(), payload.get("currentPassword"))) {
                return ResponseEntity.badRequest().body(WRONG_CURRENT_PASSWORD);
            }
        }
        return ResponseEntityUtil.buildResponse(
                facadeUserService.updateUsername(
                        oldUsername,
                        payload.get("newUsername"),
                        userPrincipal.getUsername(),
                        newCredential,
                        sessionService) != null,
                "Username updated successfully",
                "Invalid user or username");
    }

    @PutMapping("/admin/unlock-user")
    @Transactional
    public ResponseEntity<String> unlockUser(
            @AuthenticationPrincipal UserPrincipal userPrincipal,
            @RequestBody Map<String, String> payload) {

        return ResponseEntityUtil.conditionalExecuteOrError(
                userPrincipal.isAdmin(),
                () -> ResponseEntityUtil.buildResponse(
                        bruteForceProtectionService
                                .unlockUser(payload.get("username")) != null,
                        "User unlocked successfully",
                        "Invalid user or operation failed"),
                "Forbidden");
    }

}
