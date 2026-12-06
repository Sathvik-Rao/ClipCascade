package com.acme.clipcascade.repo;

import java.util.List;

import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.transaction.annotation.Transactional;

import com.acme.clipcascade.model.Users;

public interface UserRepo extends JpaRepository<Users, String> {

    Users findByUsernameIgnoreCase(String username);

    /**
     * Replaces the stored password only if it is still the value the caller
     * checked, and returns the number of rows changed (0 or 1).
     */
    @Transactional
    @Modifying(clearAutomatically = true)
    @Query("UPDATE Users u SET u.password = :newPassword WHERE u.username = :username AND u.password = :expectedPassword")
    int replacePasswordIfUnchanged(
            @Param("username") String username,
            @Param("expectedPassword") String expectedPassword,
            @Param("newPassword") String newPassword);

    List<Users> findByRole(String role);

    List<Users> findByRoleOrderByUsernameAsc(String role);

    long countByRole(String role);
}
