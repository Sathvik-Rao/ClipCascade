package com.acme.clipcascade.utils;

import com.acme.clipcascade.constants.RoleConstants;
import com.acme.clipcascade.model.Users;

public class UserValidator {
    private static final int MIN_RAW_PASSWORD_LENGTH = 12;

    /**
     * A user about to be stored. Its password must be a format 2 credential:
     * no route may create a format 1 account (docs/LOGIN_FORMAT_2.md).
     */
    public static boolean isValid(Users user) {
        return user != null
                && isValidUsername(user.getUsername())
                && LoginCredential.isCredential(user.getPassword())
                && isValidRole(user.getRole());
    }

    public static boolean isValidUsername(String username) {
        return username != null && !username.isBlank()
                && !username.startsWith(" ") && !username.endsWith(" ");
    }

    /** A password the server receives in clear, such as CC_INITIAL_ADMIN_PASSWORD. */
    public static boolean isValidRawPassword(String password) {
        return password != null && !password.isBlank() && password.length() >= MIN_RAW_PASSWORD_LENGTH;
    }

    public static boolean isValidRole(String role) {
        return role != null && (role.equals(RoleConstants.ADMIN) || role.equals(RoleConstants.USER));
    }
}
