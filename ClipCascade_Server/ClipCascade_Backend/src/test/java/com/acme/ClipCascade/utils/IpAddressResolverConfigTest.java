package com.acme.ClipCascade.utils;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.HashMap;
import java.util.Map;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.core.env.MapPropertySource;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

import com.acme.clipcascade.config.ClipCascadeProperties;
import com.acme.clipcascade.utils.IpAddressResolver;

/**
 * The proxy settings must come from Spring's configuration like every other
 * CC_* setting, so that a properties file or command-line argument works and
 * not only a process environment variable.
 */
class IpAddressResolverConfigTest {

    @AfterEach
    void reset() {
        RequestContextHolder.resetRequestAttributes();
        // The resolver keeps its settings statically; leave the default behind.
        IpAddressResolver.configure(null, null);
    }

    private static void startWith(Map<String, Object> settings) {
        Map<String, Object> properties = new HashMap<>(settings);
        // Keep the unrelated database password guard quiet.
        properties.put("CC_SERVER_DB_URL", "jdbc:postgresql://db/clipcascade");
        try (AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext()) {
            context.getEnvironment().getPropertySources()
                    .addFirst(new MapPropertySource("test", properties));
            context.register(ClipCascadeProperties.class);
            context.refresh();
        }
    }

    private static void request(String remoteAddr, String header, String value) {
        MockHttpServletRequest request = new MockHttpServletRequest();
        request.setRemoteAddr(remoteAddr);
        request.addHeader(header, value);
        RequestContextHolder.setRequestAttributes(new ServletRequestAttributes(request));
    }

    @Test
    void trustedProxiesComeFromThePropertySource() {
        startWith(Map.of("CC_TRUSTED_PROXY_CIDRS", "10.0.0.0/8"));

        request("10.0.0.1", "X-Forwarded-For", "203.0.113.9");
        assertEquals("203.0.113.9", IpAddressResolver.getUserIpAddress());

        // A peer outside the configured range is still not believed.
        request("192.0.2.7", "X-Forwarded-For", "203.0.113.9");
        assertEquals("192.0.2.7", IpAddressResolver.getUserIpAddress());
    }

    @Test
    void forwardedHeaderNameComesFromThePropertySource() {
        startWith(Map.of(
                "CC_TRUSTED_PROXY_CIDRS", "10.0.0.1",
                "CC_FORWARDED_HEADER", " X-Real-IP "));

        request("10.0.0.1", "X-Real-IP", "203.0.113.9");
        assertEquals("203.0.113.9", IpAddressResolver.getUserIpAddress());

        // The default header is no longer the one consulted.
        request("10.0.0.1", "X-Forwarded-For", "198.51.100.4");
        assertEquals("10.0.0.1", IpAddressResolver.getUserIpAddress());
    }

    @Test
    void withNothingConfiguredNoProxyIsTrusted() {
        startWith(Map.of());

        request("10.0.0.1", "X-Forwarded-For", "203.0.113.9");
        assertEquals("10.0.0.1", IpAddressResolver.getUserIpAddress());
    }

    @Test
    void blankSettingsKeepTheDefaults() {
        startWith(Map.of("CC_TRUSTED_PROXY_CIDRS", "  ", "CC_FORWARDED_HEADER", "  "));
        request("10.0.0.1", "X-Forwarded-For", "203.0.113.9");
        assertEquals("10.0.0.1", IpAddressResolver.getUserIpAddress());

        startWith(Map.of("CC_TRUSTED_PROXY_CIDRS", "10.0.0.1", "CC_FORWARDED_HEADER", "  "));
        request("10.0.0.1", "X-Forwarded-For", "203.0.113.9");
        assertEquals("203.0.113.9", IpAddressResolver.getUserIpAddress());
    }
}
