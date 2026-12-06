package com.acme.ClipCascade.controller;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.util.Map;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import com.acme.clipcascade.config.ClipCascadeProperties;
import com.acme.clipcascade.constants.RoleConstants;
import com.acme.clipcascade.controller.ClipCascadeController;
import com.acme.clipcascade.model.UserPrincipal;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.service.BruteForceProtectionService;
import com.acme.clipcascade.service.CaptchaService;
import com.acme.clipcascade.service.DonationService;
import com.acme.clipcascade.service.FacadeUserService;
import com.acme.clipcascade.service.OnlineUsersService;
import com.acme.clipcascade.service.SessionService;
import com.acme.clipcascade.service.UserInfoService;
import com.acme.clipcascade.service.UserService;
import com.acme.clipcascade.service.WebSocketStatsService;

/**
 * The admin password-reset route takes no current password, so it must not be
 * usable on the caller's own account: a stolen admin session could otherwise
 * replace the admin password without knowing it.
 */
@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class AdminPasswordRouteTest {

    private static final String DIGEST = "a".repeat(128);

    @Mock private ClipCascadeProperties clipCascadeProperties;
    @Mock private FacadeUserService facadeUserService;
    @Mock private UserService userService;
    @Mock private CaptchaService captchaService;
    @Mock private UserInfoService userInfoService;
    @Mock private SessionService sessionService;
    @Mock private BruteForceProtectionService bruteForceProtectionService;
    @Mock private WebSocketStatsService webSocketStatsService;
    @Mock private DonationService donationService;
    @Mock private OnlineUsersService onlineUsersService;

    private ClipCascadeController controller() {
        return new ClipCascadeController(
                clipCascadeProperties, facadeUserService, userService, null, captchaService,
                userInfoService, sessionService, bruteForceProtectionService,
                webSocketStatsService, onlineUsersService, donationService);
    }

    private UserPrincipal principal(String username, String role) {
        Users user = new Users();
        user.setUsername(username);
        user.setPassword("irrelevant");
        user.setRole(role);
        return new UserPrincipal(user, bruteForceProtectionService);
    }

    private ResponseEntity<String> reset(UserPrincipal caller, String target) {
        return controller().updateUserPassword(
                caller, Map.of("username", target, "newPassword", DIGEST));
    }

    @Test
    void adminCannotResetTheirOwnPasswordThroughTheAdminRoute() {
        ResponseEntity<String> response = reset(principal("admin", RoleConstants.ADMIN), "admin");

        assertEquals(HttpStatus.BAD_REQUEST, response.getStatusCode());
        assertTrue(response.getBody().contains("/update-password"));
        verify(facadeUserService, never()).updatePassword(anyString(), anyString(), any());
    }

    @Test
    void ownAccountIsRecognisedWhateverTheLetterCase() {
        // Account lookups ignore case, so a differently cased name is the same account.
        ResponseEntity<String> response = reset(principal("admin", RoleConstants.ADMIN), "ADMIN");

        assertEquals(HttpStatus.BAD_REQUEST, response.getStatusCode());
        verify(facadeUserService, never()).updatePassword(anyString(), anyString(), any());
    }

    @Test
    void adminCanStillResetAnotherUsersPassword() {
        when(facadeUserService.updatePassword(eq("alice"), eq(DIGEST), any())).thenReturn(new Users());

        ResponseEntity<String> response = reset(principal("admin", RoleConstants.ADMIN), "alice");

        assertEquals(HttpStatus.OK, response.getStatusCode());
        assertEquals("Password updated successfully", response.getBody());
    }

    @Test
    void nonAdminIsStillForbidden() {
        ResponseEntity<String> response = reset(principal("alice", RoleConstants.USER), "alice");

        assertEquals(HttpStatus.FORBIDDEN, response.getStatusCode());
        verify(facadeUserService, never()).updatePassword(anyString(), anyString(), any());
    }
}
