package com.acme.clipcascade.utils;

import java.util.function.Supplier;

import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import jakarta.persistence.EntityNotFoundException;

public class ResponseEntityUtil {
    public static ResponseEntity<String> buildResponse(boolean condition, String successMessage, String errorMessage) {
        return condition ? ResponseEntity.ok(successMessage) : ResponseEntity.badRequest().body(errorMessage);
    }

    @SuppressWarnings("unchecked")
    public static <T> ResponseEntity<T> executeWithResponse(Supplier<T> action) {
        try {
            return ResponseEntity.ok(action.get());
        } catch (IllegalArgumentException e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST).body((T) "Invalid request");
        } catch (EntityNotFoundException e) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).body((T) "Not found");
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body((T) "Internal server error");
        }
    }

    @SuppressWarnings("unchecked")
    public static <T> ResponseEntity<T> conditionalExecuteOrError(boolean condition,
            Supplier<ResponseEntity<T>> successAction,
            String errorMessage) {

        return condition
                ? successAction.get()
                : ResponseEntity.status(resolveErrorStatus(errorMessage)).body((T) errorMessage);
    }

    private static HttpStatus resolveErrorStatus(String errorMessage) {
        if ("Forbidden".equalsIgnoreCase(errorMessage)) {
            return HttpStatus.FORBIDDEN;
        }
        return HttpStatus.BAD_REQUEST;
    }
}
