package com.acme.clipcascade.service;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.security.authentication.BadCredentialsException;
import org.springframework.security.core.userdetails.UserDetails;
import org.springframework.security.core.userdetails.UserDetailsPasswordService;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.core.userdetails.UsernameNotFoundException;
import org.springframework.stereotype.Service;

import com.acme.clipcascade.model.UserPrincipal;
import com.acme.clipcascade.model.Users;
import com.acme.clipcascade.repo.UserRepo;

@Service
public class MyUserDetailsService implements UserDetailsService, UserDetailsPasswordService {

    private static final Logger logger = LoggerFactory.getLogger(MyUserDetailsService.class);

    private final UserRepo userRepo;
    private final BruteForceProtectionService bruteForceProtectionService;

    MyUserDetailsService(
            UserRepo userRepo,
            BruteForceProtectionService bruteForceProtectionService) {

        this.userRepo = userRepo;
        this.bruteForceProtectionService = bruteForceProtectionService;
    }

    @Override
    public UserDetails loadUserByUsername(String username) throws UsernameNotFoundException {
        return userRepo.findById(username)
                .map(user -> new UserPrincipal(
                        user,
                        bruteForceProtectionService))
                .orElseThrow(() -> new UsernameNotFoundException("User not found: " + username));
    }

    /**
     * Stores the encoded format 2 credential of an account that has just
     * proven its format 1 password (docs/LOGIN_FORMAT_2.md), but only if the
     * stored value is still the one that was checked. If it changed in the
     * meantime (an administrator set a new password, or another sign-in moved
     * the account first), that value is kept and this sign-in fails.
     */
    @Override
    public UserDetails updatePassword(UserDetails user, String newPassword) {
        if (userRepo.replacePasswordIfUnchanged(user.getUsername(), user.getPassword(), newPassword) != 1) {
            logger.warn("Did not move account {} to sign-in format 2: its password changed during the sign-in",
                    user.getUsername());
            throw new BadCredentialsException("Bad credentials");
        }
        logger.info("Moved account {} to sign-in format 2", user.getUsername());
        Users saved = userRepo.findById(user.getUsername())
                .orElseThrow(() -> new UsernameNotFoundException("User not found: " + user.getUsername()));
        return new UserPrincipal(saved, bruteForceProtectionService);
    }

}
