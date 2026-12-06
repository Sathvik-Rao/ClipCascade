package com.acme.clipcascade.config;

import java.io.IOException;
import java.nio.charset.StandardCharsets;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.springframework.web.filter.OncePerRequestFilter;

import com.acme.clipcascade.utils.LoginCredential;

/**
 * Lets only format 2 sign-in requests reach authentication
 * (docs/LOGIN_FORMAT_2.md).
 *
 * A request without login_format=2 comes from a client older than this
 * server: it carries the unsalted SHA3-512 digest, which this server no longer
 * accepts as a password. It is answered with 426 before any password check,
 * so it neither signs in nor counts as a failed attempt. A format 2 request
 * whose fields have the wrong shape is answered with 400.
 */
public class LoginFormatFilter extends OncePerRequestFilter {

    public static final String FORMAT_PARAMETER = "login_format";

    static final String OLD_CLIENT_MESSAGE = "This ClipCascade server needs sign-in format "
            + LoginCredential.FORMAT + ". Update ClipCascade on this device, then sign in again.";
    static final String MALFORMED_MESSAGE = "Malformed sign-in request for sign-in format "
            + LoginCredential.FORMAT + ".";

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        return !("POST".equals(request.getMethod()) && "/login".equals(request.getServletPath()));
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain chain) throws ServletException, IOException {

        if (!LoginCredential.FORMAT.equals(request.getParameter(FORMAT_PARAMETER))) {
            // RFC 9110 asks a 426 to name what to upgrade to.
            response.setHeader("Upgrade", "ClipCascade-login/" + LoginCredential.FORMAT);
            reject(response, 426, OLD_CLIENT_MESSAGE);
            return;
        }
        String legacy = request.getParameter(LoginRequestDetails.LEGACY_PASSWORD_PARAMETER);
        if (!LoginCredential.isCredential(request.getParameter("password"))
                || (legacy != null && !LoginCredential.isLegacy(legacy))) {
            reject(response, 400, MALFORMED_MESSAGE);
            return;
        }
        chain.doFilter(request, response);
    }

    private static void reject(HttpServletResponse response, int status, String message) throws IOException {
        response.setStatus(status);
        response.setHeader("Cache-Control", "no-store");
        response.setContentType("text/plain;charset=UTF-8");
        response.getOutputStream().write(message.getBytes(StandardCharsets.UTF_8));
    }
}
