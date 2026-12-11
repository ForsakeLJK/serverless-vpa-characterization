package vpaexp.cart;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.io.IOException;
import java.lang.management.ManagementFactory;

@RestController
class CartController {
    private final CartService cart;
    private final RequestTrace trace;
    private final ObjectMapper json;

    CartController(CartService cart, RequestTrace trace, ObjectMapper json) {
        this.cart = cart;
        this.trace = trace;
        this.json = json;
    }

    @GetMapping("/")
    ResponseEntity<String> health() { return ResponseEntity.ok("\"ok\""); }

    @PostMapping("/")
    ObjectNode invoke(@RequestBody JsonNode event, HttpServletRequest request) throws IOException, InterruptedException {
        var admission = (RequestTrace.Admission) request.getAttribute("admission");
        double dispatch = (System.nanoTime() - admission.start()) / 1e9;
        trace.record(request, "dispatch", json.createObjectNode().put("active", admission.active())
                .put("created", admission.created()).put("dispatch", dispatch));
        var threads = ManagementFactory.getThreadMXBean();
        long cpu = threads.getCurrentThreadCpuTime();
        long start = System.nanoTime();
        double begin = RequestTrace.now();
        ObjectNode result = cart.invoke(event);
        double end = RequestTrace.now();
        double seconds = (System.nanoTime() - start) / 1e9;
        double cpuSeconds = (threads.getCurrentThreadCpuTime() - cpu) / 1e9;
        trace.record(request, "handler_completed", json.createObjectNode());
        return result.put("kernel_start", begin).put("kernel_end", end).put("kernel_s", seconds)
                .put("cpu_s", cpuSeconds).put("dispatch_s", dispatch).put("worker", admission.worker())
                .put("created", admission.created()).put("reused", admission.reused()).put("active", admission.active());
    }

    @ExceptionHandler(Exception.class)
    ResponseEntity<ObjectNode> error(Exception failure, HttpServletRequest request) throws IOException {
        String detail = failure.toString();
        trace.record(request, "error", json.createObjectNode().put("stage", "handler")
                .put("exception_type", failure.getClass().getSimpleName()).put("detail", detail));
        return ResponseEntity.internalServerError().body(json.createObjectNode().put("error", detail));
    }
}
