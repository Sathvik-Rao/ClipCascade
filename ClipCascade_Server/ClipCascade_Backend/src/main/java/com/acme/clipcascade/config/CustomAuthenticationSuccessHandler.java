package com.acme.clipcascade.config;

import java.io.IOException;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.security.core.Authentication;
import org.springframework.security.web.WebAttributes;
import org.springframework.security.web.authentication.AuthenticationSuccessHandler;

import com.acme.clipcascade.constants.ServerConstants;
import com.acme.clipcascade.model.IpAttemptDetails;
import com.acme.clipcascade.service.BruteForceProtectionService;
import com.acme.clipcascade.service.FacadeUserService;

public class CustomAuthenticationSuccessHandler implements AuthenticationSuccessHandler {

    private final BruteForceProtectionService bruteForceProtectionService;
    private final FacadeUserService facadeUserService;
    private final SessionLifetime sessionLifetime;

    public CustomAuthenticationSuccessHandler(
            BruteForceProtectionService bruteForceProtectionService,
            FacadeUserService facadeUserService,
            SessionLifetime sessionLifetime) {

        this.bruteForceProtectionService = bruteForceProtectionService;
        this.facadeUserService = facadeUserService;
        this.sessionLifetime = sessionLifetime;
    }

    @Override
    public void onAuthenticationSuccess(
            HttpServletRequest request,
            HttpServletResponse response,
            Authentication authentication) throws IOException {

        // The session began with the short idle timeout of a visitor that has
        // not logged in. Done first, so that a failure in the bookkeeping below
        // cannot leave a logged-in session on that short timeout.
        sessionLifetime.onLogin(request.getSession());

        // Remove current user ip from the brute force tracker
        IpAttemptDetails ipDetails = bruteForceProtectionService.removeIpDetails(authentication.getName());

        // save ip details to the database
        facadeUserService.setLoginDetails(authentication.getName(), ipDetails);

        request.getSession().removeAttribute(ServerConstants.DEFAULT_PASSWORD_PROMPT_SHOWN);

        // A failed attempt saved by an older version keeps the request it
        // failed with, password field included (LoginFailureHandler).
        request.getSession().removeAttribute(WebAttributes.AUTHENTICATION_EXCEPTION);

        // Redirect to the home page
        response.sendRedirect("/");
    }
}
