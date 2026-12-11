package vpaexp.cart;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.concurrent.atomic.AtomicInteger;

@Component
class RequestTrace extends OncePerRequestFilter {
    record Admission(long start, int active, int created, int worker, boolean reused) {}
    private final AtomicInteger active = new AtomicInteger();
    private final AtomicInteger created = new AtomicInteger();
    private final ThreadLocal<Integer> worker = new ThreadLocal<>();
    private final String log = System.getenv("WORKER_EVENT_LOG");
    private final ObjectMapper json;

    RequestTrace(ObjectMapper json) { this.json = json; }

    static double now() {
        Instant now = Instant.now();
        return now.getEpochSecond() + now.getNano() / 1e9;
    }

    synchronized void record(HttpServletRequest request, String event, ObjectNode fields) throws IOException {
        fields.put("event", event).put("t", now()).put("id", request.getHeader("X-Request-ID"));
        String line = json.writeValueAsString(fields);
        if (log == null) System.out.println(line);
        else Files.writeString(Path.of(log), line + "\n", StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res, FilterChain chain)
            throws ServletException, IOException {
        if (!req.getMethod().equals("POST") || !req.getRequestURI().equals("/")) {
            chain.doFilter(req, res);
            return;
        }
        long start = System.nanoTime();
        Integer id = worker.get();
        boolean reused = id != null;
        if (!reused) {
            id = created.incrementAndGet();
            worker.set(id);
        }
        var admission = new Admission(start, active.incrementAndGet(), created.get(), id, reused);
        req.setAttribute("admission", admission);
        try {
            chain.doFilter(req, res);
            res.flushBuffer();
            record(req, "response_written", json.createObjectNode().put("http_status", res.getStatus()));
        } finally {
            active.decrementAndGet();
        }
    }
}
