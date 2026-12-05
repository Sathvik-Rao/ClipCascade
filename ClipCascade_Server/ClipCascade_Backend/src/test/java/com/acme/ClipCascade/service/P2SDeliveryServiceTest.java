package com.acme.ClipCascade.service;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.security.Principal;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import org.junit.jupiter.api.Test;
import org.springframework.messaging.Message;
import org.springframework.messaging.simp.SimpMessageHeaderAccessor;
import org.springframework.messaging.simp.SimpMessageType;
import org.springframework.messaging.simp.SimpMessagingTemplate;
import org.springframework.messaging.simp.stomp.StompCommand;
import org.springframework.messaging.simp.stomp.StompHeaderAccessor;
import org.springframework.messaging.simp.user.SimpSession;
import org.springframework.messaging.simp.user.SimpUser;
import org.springframework.messaging.simp.user.SimpUserRegistry;
import org.springframework.messaging.support.MessageBuilder;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.messaging.SessionConnectEvent;
import org.springframework.web.socket.messaging.SessionDisconnectEvent;

import com.acme.clipcascade.model.ClipboardData;
import com.acme.clipcascade.service.P2SDeliveryService;

class P2SDeliveryServiceTest {

    private static final Principal ALICE = () -> "alice";
    private static final String QUEUE = "/queue/cliptext";

    private final SimpMessagingTemplate messaging = mock(SimpMessagingTemplate.class);
    private final SimpUserRegistry registry = mock(SimpUserRegistry.class);
    private final P2SDeliveryService service = new P2SDeliveryService(messaging, registry);

    private static StompHeaderAccessor frame(StompCommand command, String session,
            Map<String, Object> attributes) {
        StompHeaderAccessor headers = StompHeaderAccessor.create(command);
        headers.setSessionId(session);
        headers.setSessionAttributes(attributes);
        headers.setUser(ALICE);
        return headers;
    }

    private static StompHeaderAccessor subscription(StompCommand command, String id,
            Map<String, Object> attributes) {
        StompHeaderAccessor headers = frame(command, "socket-1", attributes);
        headers.setSubscriptionId(id);
        return headers;
    }

    private void disconnect(String session, Map<String, Object> attributes) {
        StompHeaderAccessor headers = frame(StompCommand.DISCONNECT, session, attributes);
        Message<byte[]> message = MessageBuilder.createMessage(new byte[0], headers.getMessageHeaders());
        service.onDisconnect(new SessionDisconnectEvent(this, message, session, CloseStatus.NORMAL));
    }

    // --- per-account socket cap ---

    @Test
    void parallelConnectsCannotExceedThePerAccountCap() throws Exception {
        int attempts = 64;
        long cap = 3;
        ExecutorService pool = Executors.newFixedThreadPool(16);
        CountDownLatch start = new CountDownLatch(1);
        CountDownLatch done = new CountDownLatch(attempts);
        AtomicInteger admitted = new AtomicInteger();
        try {
            for (int i = 0; i < attempts; i++) {
                String session = "socket-" + i;
                pool.execute(() -> {
                    try {
                        start.await();
                        if (service.admit(frame(StompCommand.CONNECT, session, new HashMap<>()), cap)) {
                            admitted.incrementAndGet();
                        }
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                    } finally {
                        done.countDown();
                    }
                });
            }
            start.countDown();
            assertTrue(done.await(20, TimeUnit.SECONDS));
        } finally {
            pool.shutdownNow();
        }
        // The user registry lists no session yet for any of them, which is
        // exactly the window in which every CONNECT used to be let through.
        assertEquals(cap, admitted.get());
    }

    @Test
    void aSlotIsReleasedOnceWhenItsSocketDisconnects() {
        Map<String, Object> first = new HashMap<>();
        assertTrue(service.admit(frame(StompCommand.CONNECT, "a", first), 2));
        assertTrue(service.admit(frame(StompCommand.CONNECT, "b", new HashMap<>()), 2));
        assertFalse(service.admit(frame(StompCommand.CONNECT, "c", new HashMap<>()), 2));

        disconnect("a", first);
        // A repeated disconnect, and the disconnect of the refused socket,
        // must not free slots that other sockets still hold.
        disconnect("a", first);
        disconnect("c", new HashMap<>());

        assertTrue(service.admit(frame(StompCommand.CONNECT, "d", new HashMap<>()), 2));
        assertFalse(service.admit(frame(StompCommand.CONNECT, "e", new HashMap<>()), 2));
    }

    @Test
    void aRepeatedConnectFrameOnOneSocketUsesOneSlot() {
        Map<String, Object> attributes = new HashMap<>();
        assertTrue(service.admit(frame(StompCommand.CONNECT, "a", attributes), 1));
        assertTrue(service.admit(frame(StompCommand.CONNECT, "a", attributes), 1));
        assertFalse(service.admit(frame(StompCommand.CONNECT, "b", new HashMap<>()), 1));
    }

    @Test
    void aSocketThatAlreadyClosedCannotTakeASlot() {
        Map<String, Object> attributes = new HashMap<>();
        disconnect("a", attributes);
        assertFalse(service.admit(frame(StompCommand.CONNECT, "a", attributes), 1));
        assertTrue(service.admit(frame(StompCommand.CONNECT, "b", new HashMap<>()), 1));
    }

    @Test
    void noCapMeansEveryConnectIsAdmitted() {
        for (int i = 0; i < 50; i++) {
            assertTrue(service.admit(frame(StompCommand.CONNECT, "s" + i, new HashMap<>()), -1));
        }
    }

    // --- one clipboard subscription per socket ---

    @Test
    void unsubscribeWithAnotherIdDoesNotFreeTheSubscriptionSlot() {
        Map<String, Object> attributes = new HashMap<>();
        assertTrue(service.admit(subscription(StompCommand.SUBSCRIBE, "sub-A", attributes), -1));

        assertTrue(service.admit(subscription(StompCommand.UNSUBSCRIBE, "bogus", attributes), -1));

        assertFalse(service.admit(subscription(StompCommand.SUBSCRIBE, "sub-B", attributes), -1),
                "a second subscription would duplicate every delivery to this socket");
    }

    @Test
    void unsubscribeWithTheSubscribedIdFreesTheSlot() {
        Map<String, Object> attributes = new HashMap<>();
        assertTrue(service.admit(subscription(StompCommand.SUBSCRIBE, "sub-A", attributes), -1));
        assertTrue(service.admit(subscription(StompCommand.UNSUBSCRIBE, "sub-A", attributes), -1));
        assertTrue(service.admit(subscription(StompCommand.SUBSCRIBE, "sub-B", attributes), -1));
    }

    @Test
    void subscribeWithoutAnIdIsRefused() {
        assertFalse(service.admit(subscription(StompCommand.SUBSCRIBE, null, new HashMap<>()), -1));
    }

    // --- receive limits ---

    private Map<String, Object> connectWithLimit(String session, String limit) {
        Map<String, Object> attributes = new HashMap<>();
        StompHeaderAccessor connect = frame(StompCommand.CONNECT, session, attributes);
        if (limit != null) {
            connect.setNativeHeader(P2SDeliveryService.RECEIVE_LIMIT_HEADER, limit);
        }
        P2SDeliveryService.recordCapabilities(connect);
        service.onConnect(new SessionConnectEvent(this,
                MessageBuilder.createMessage(new byte[0], connect.getMessageHeaders()), ALICE));
        return attributes;
    }

    private void aliceHasSockets(String... sessions) {
        Set<SimpSession> simpSessions = new LinkedHashSet<>();
        for (String id : sessions) {
            SimpSession session = mock(SimpSession.class);
            when(session.getId()).thenReturn(id);
            simpSessions.add(session);
        }
        SimpUser user = mock(SimpUser.class);
        when(user.getSessions()).thenReturn(simpSessions);
        when(registry.getUser("alice")).thenReturn(user);
    }

    private SimpMessageHeaderAccessor from(String session, Map<String, Object> attributes) {
        SimpMessageHeaderAccessor headers = SimpMessageHeaderAccessor.create(SimpMessageType.MESSAGE);
        headers.setSessionId(session);
        headers.setSessionAttributes(attributes);
        return headers;
    }

    private static ClipboardData message(int payloadLength, Object declaredSize) {
        Map<String, Object> metadata = new HashMap<>();
        if (declaredSize != null) {
            metadata.put("contentSizeBytes", declaredSize);
        }
        return new ClipboardData("x".repeat(payloadLength), "text", metadata);
    }

    /** Largest frame an honest client builds for the given content size. */
    private static int largestFrameFor(int contentSize) {
        return contentSize * 8 + 64 * 1024;
    }

    @Test
    void understatedSizeDoesNotBypassARecipientsLimit() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("limited", "1000");
        aliceHasSockets("sender", "limited");

        // Declares ten bytes, but the frame is too large to carry 1000 or fewer.
        service.send("alice", message(largestFrameFor(1000) + 1, 10), from("sender", sender));

        verify(messaging, never()).convertAndSendToUser(eq("limited"), anyString(), any(), anyMap());
        verify(messaging, never()).convertAndSendToUser(eq("alice"), anyString(), any());
        // The sender still gets its own copy; limits never drop that.
        verify(messaging).convertAndSendToUser(eq("sender"), eq(QUEUE), any(), anyMap());
    }

    @Test
    void missingSizeIsMeasuredFromTheFrame() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("limited", "1000");
        aliceHasSockets("sender", "limited");

        service.send("alice", message(largestFrameFor(1000) + 1, null), from("sender", sender));

        verify(messaging, never()).convertAndSendToUser(eq("limited"), anyString(), any(), anyMap());
        verify(messaging, never()).convertAndSendToUser(eq("alice"), anyString(), any());
    }

    @Test
    void invalidSizeIsMeasuredFromTheFrame() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("limited", "1000");
        aliceHasSockets("sender", "limited");

        service.send("alice", message(largestFrameFor(1000) + 1, "ten"), from("sender", sender));

        verify(messaging, never()).convertAndSendToUser(eq("limited"), anyString(), any(), anyMap());
    }

    @Test
    void honestFrameWithinTheLimitIsStillBroadcast() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("limited", "1000");
        aliceHasSockets("sender", "limited");
        ClipboardData data = message(largestFrameFor(1000), 1000);

        service.send("alice", data, from("sender", sender));

        // Nothing needs filtering, so the plain user-wide broadcast is kept.
        verify(messaging).convertAndSendToUser("alice", QUEUE, data);
    }

    @Test
    void declaredSizeAboveTheLimitIsStillFiltered() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("limited", "1000");
        aliceHasSockets("sender", "limited");

        service.send("alice", message(16, 1001), from("sender", sender));

        verify(messaging, never()).convertAndSendToUser(eq("limited"), anyString(), any(), anyMap());
    }

    @Test
    void unlimitedRecipientsAreNeverFiltered() {
        Map<String, Object> sender = connectWithLimit("sender", null);
        connectWithLimit("open", "unlimited");
        aliceHasSockets("sender", "open");
        ClipboardData data = message(largestFrameFor(1000) + 1, 10);

        service.send("alice", data, from("sender", sender));

        verify(messaging).convertAndSendToUser("alice", QUEUE, data);
    }
}
