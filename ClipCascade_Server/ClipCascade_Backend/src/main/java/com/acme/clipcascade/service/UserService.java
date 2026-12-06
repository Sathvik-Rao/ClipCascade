package com.acme.clipcascade.service;

import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Consumer;
import java.util.function.Predicate;

import org.springframework.stereotype.Service;

import com.acme.clipcascade.config.LoginPasswordEncoder;
import com.acme.clipcascade.constants.RoleConstants;
import com.acme.clipcascade.constants.ServerConstants;
import com.acme.clipcascade.model.PageResponse;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.repo.UserRepo;
import com.acme.clipcascade.utils.LoginCredential;
import com.acme.clipcascade.utils.PagingUtility;
import com.acme.clipcascade.utils.UserValidator;

@Service
public class UserService {

    private static final String DEFAULT_ADMIN_LEGACY_CREDENTIAL = LoginCredential
            .legacy(ServerConstants.DEFAULT_ADMIN_PASSWORD);

    private final UserRepo userRepo;
    private final LoginPasswordEncoder loginPasswordEncoder;
    // Format 2 credentials of the default password by admin username. Deriving
    // one costs a good part of a second, and the admin page asks on every load.
    private final Map<String, String> defaultAdminCredentials = new ConcurrentHashMap<>();

    public UserService(UserRepo userRepo, LoginPasswordEncoder loginPasswordEncoder) {
        this.userRepo = userRepo;
        this.loginPasswordEncoder = loginPasswordEncoder;
    }

    public boolean usesDefaultAdminPassword(String username) {
        return userRepo.findById(username)
                .filter(user -> RoleConstants.ADMIN.equals(user.getRole()))
                .map(user -> LoginPasswordEncoder.isLegacy(user.getPassword())
                        ? loginPasswordEncoder.matchesLegacy(DEFAULT_ADMIN_LEGACY_CREDENTIAL, user.getPassword())
                        : loginPasswordEncoder.matches(
                                defaultAdminCredentials.computeIfAbsent(user.getUsername(),
                                        name -> LoginCredential.derive(name, ServerConstants.DEFAULT_ADMIN_PASSWORD)),
                                user.getPassword()))
                .orElse(false);
    }

    /**
     * Creates an account from a password the server received in clear
     * (CC_INITIAL_ADMIN_PASSWORD): stored as its format 2 credential, as if
     * a client had signed it up.
     */
    public void createUserFromRawPassword(
            String username,
            String rawPassword,
            String role,
            boolean enabled) {

        userRepo.save(new Users(
                username,
                loginPasswordEncoder.encode(LoginCredential.derive(username, rawPassword)),
                role,
                enabled));
    }

    public boolean isTableEmpty() {
        return userRepo.count() == 0;
    }

    /** Stores a new user; the caller has checked that the password is a format 2 credential. */
    public Users registerUser(Users user) {
        user.setPassword(loginPasswordEncoder.encode(user.getPassword())); // hash the credential
        return userRepo.save(user); // save user
    }

    public boolean userExists(String username) {
        return userRepo.findByUsernameIgnoreCase(username) != null;
    }

    /** Whether the account still stores a format 1 password, not yet moved to format 2. */
    public boolean hasLegacyPassword(String username) {
        return UserValidator.isValidUsername(username)
                && userRepo.findById(username)
                        .map(user -> LoginPasswordEncoder.isLegacy(user.getPassword()))
                        .orElse(false);
    }

    /** Checks a format 2 credential; a format 1 account never matches. */
    public boolean passwordMatches(String username, String credential) {
        if (!UserValidator.isValidUsername(username) || !LoginCredential.isCredential(credential)) {
            return false;
        }

        Users user = userRepo.findById(username).orElse(null);
        return user != null && loginPasswordEncoder.matches(credential, user.getPassword());
    }

    public List<Users> getUsers(String role) {
        List<Users> users = userRepo.findByRoleOrderByUsernameAsc(role);
        users.forEach(user -> {
            user.setPassword(null);
        }); // Set password to null
        return users;
    }

    private static final Map<String, Comparator<Users>> USERS_COMPARATORS = Map.of(
            "username", Comparator.comparing(Users::getUsername,
                    Comparator.nullsLast(String.CASE_INSENSITIVE_ORDER)),
            "enabled", Comparator.comparing(Users::getEnabled,
                    Comparator.nullsLast(Boolean::compare)));

    /**
     * Server-side paged/sorted/searched view of users with the given role.
     * Used by the admin panel; the legacy getUsers(role) endpoint is preserved.
     */
    public PageResponse<Users> getUsersPage(
            String role,
            int page,
            int size,
            String sort,
            String direction,
            String search) {

        List<Users> users = userRepo.findByRole(role);
        users.forEach(user -> user.setPassword(null));

        String needle = (search == null) ? "" : search.trim().toLowerCase();
        Predicate<Users> filter = needle.isEmpty()
                ? null
                : u -> PagingUtility.contains(u.getUsername(), needle);

        String effectiveSort = (sort == null || sort.isEmpty()) ? "username" : sort;
        String effectiveDir = (direction == null || direction.isEmpty()) ? "asc" : direction;

        return PagingUtility.apply(
                users,
                filter,
                USERS_COMPARATORS,
                effectiveSort,
                effectiveDir,
                page,
                size,
                search);
    }

    public long countUsers() {
        return userRepo.countByRole(RoleConstants.USER);
    }

    public List<Users> getAllUsers() {
        List<Users> users = userRepo.findAll();
        users.forEach(user -> {
            user.setPassword(null);
        }); // Set password to null
        return users;
    }

    public Users verifyAdminExistence() {
        List<Users> users = userRepo.findByRole(RoleConstants.ADMIN);

        if (users.isEmpty()) {
            throw new IllegalStateException("No admin user exists!");
        }

        if (users.size() > 1) {
            throw new IllegalStateException("More than one admin user exists!");
        }

        return users.get(0);
    }

    public boolean deleteUser(String username) {
        return userRepo.findById(username).map(user -> {
            userRepo.deleteById(username);
            return true;
        }).orElse(false);
    }

    /**
     * Renames an account. The username salts the format 2 credential, so the
     * old stored value cannot be kept: newCredential is the credential for
     * the new username.
     */
    public Users updateUsername(
            String oldUsername,
            String newUsername,
            String newCredential) {

        Users oldUser = userRepo.findById(oldUsername).get();
        Users newUser = new Users(
                newUsername,
                loginPasswordEncoder.encode(newCredential),
                oldUser.getRole(),
                oldUser.getEnabled()); // clone user with new username

        userRepo.deleteById(oldUsername); // first delete the old user

        return userRepo.save(newUser); // then save the new user
    }

    public Users updatePassword(String username, String newCredential) {
        if (!UserValidator.isValidUsername(username)
                || !LoginCredential.isCredential(newCredential)) {

            return null;
        }

        return updateUserField(username, user -> user.setPassword(loginPasswordEncoder.encode(newCredential)));
    }

    public Users updateUserRole(String username, String role) {
        if (!UserValidator.isValidUsername(username)
                || !UserValidator.isValidRole(role)) {

            return null;
        }

        return updateUserField(username, user -> user.setRole(role));
    }

    public Users updateUserStatus(String username, boolean enable) {
        if (!UserValidator.isValidUsername(username)) {
            return null;
        }

        return updateUserField(username, user -> user.setEnabled(enable));
    }

    public boolean isNonAdminUser(String username) {
        if (!UserValidator.isValidUsername(username)) {
            return true;
        }

        Users user = userRepo.findById(username).orElse(null);
        return user == null || !RoleConstants.ADMIN.equals(user.getRole());
    }

    private Users updateUserField(String username, Consumer<Users> updater) {
        return userRepo.findById(username)
                .map(user -> {
                    updater.accept(user);
                    return userRepo.save(user);
                })
                .orElse(null);
    }

}
