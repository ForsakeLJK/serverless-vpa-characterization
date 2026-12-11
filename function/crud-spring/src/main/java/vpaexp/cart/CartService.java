package vpaexp.cart;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

@Service
class CartService {
    private final ObjectMapper json;
    private final String database;
    private final HttpClient http = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build();

    CartService(ObjectMapper json) {
        this.json = json;
        URI url = URI.create(System.getenv("CART_DATABASE_URL"));
        if (!("http".equals(url.getScheme()) || "https".equals(url.getScheme())) || url.getHost() == null
                || url.getUserInfo() != null || url.getQuery() != null || url.getFragment() != null
                || url.getPath().replace("/", "").isEmpty()) {
            throw new IllegalArgumentException("Expected a CouchDB database URL");
        }
        database = url.toString().replaceAll("/+$", "");
    }

    private static String encode(String value) {
        return URLEncoder.encode(value, StandardCharsets.UTF_8);
    }

    private HttpResponse<byte[]> send(HttpRequest request, int expected) throws IOException, InterruptedException {
        var response = http.send(request, HttpResponse.BodyHandlers.ofByteArray());
        if (response.statusCode() != expected) {
            throw new IOException("CouchDB " + request.method() + " HTTP " + response.statusCode()
                    + ", retry-after=" + response.headers().firstValue("Retry-After").orElse(""));
        }
        return response;
    }

    private ObjectNode summarize(JsonNode rows) {
        ObjectNode summary = json.createObjectNode();
        var lines = summary.putArray("lines");
        long total = 0;
        for (var row : rows) {
            var item = row.required("doc");
            long quantity = item.required("quantity").longValue();
            long delivered = 0;
            for (var part : item.required("deliveries")) delivered += part.required("quantity").longValue();
            if (delivered != quantity) throw new IllegalArgumentException("Delivery quantity mismatch for " + item.get("sku"));
            long discount = 0;
            for (var entry : item.required("discounts")) discount += entry.required("amount_cents").longValue();
            long amount = quantity * item.required("unit_price_cents").longValue() - discount;
            var line = lines.addObject();
            for (var key : new String[]{"sku", "options", "deliveries", "quantity"}) line.set(key, item.required(key));
            line.put("discount_cents", discount).put("line_total_cents", amount);
            total += amount;
        }
        return summary.put("total_cents", total);
    }

    ObjectNode invoke(JsonNode event) throws IOException, InterruptedException {
        var items = event.required("lines");
        if (!items.isArray() || items.size() != 5) throw new IllegalArgumentException("Expected five workwear lines");
        String cart = UUID.randomUUID().toString().replace("-", "");
        URI query = URI.create(database + "/_all_docs?startkey=" + encode(json.writeValueAsString(cart + ":"))
                + "&endkey=" + encode(json.writeValueAsString(cart + ";")) + "&inclusive_end=false&include_docs=true");
        var get = HttpRequest.newBuilder(query).GET().build();
        var result = json.createObjectNode();
        var summaries = result.putArray("result");
        long dbNanos = 0, bytes = 0;
        int maxBytes = 0;
        String server = null;
        for (var item : items) {
            ObjectNode document = item.deepCopy();
            document.put("cart_id", cart);
            URI uri = URI.create(database + "/" + encode(cart + ":" + item.required("product_id").asText()));
            var put = HttpRequest.newBuilder(uri).header("Content-Type", "application/json")
                    .PUT(HttpRequest.BodyPublishers.ofByteArray(json.writeValueAsBytes(document))).build();
            long start = System.nanoTime();
            send(put, 201);
            dbNanos += System.nanoTime() - start;
            summaries.addObject();
            start = System.nanoTime();
            var response = send(get, 200);
            dbNanos += System.nanoTime() - start;
            byte[] raw = response.body();
            bytes += raw.length;
            maxBytes = Math.max(maxBytes, raw.length);
            server = response.headers().firstValue("Server").orElse(null);
            summaries.add(summarize(json.readTree(raw).required("rows")));
        }
        result.putObject("calibration_context").put("backend_server", server);
        result.putObject("measurements").put("db_s", dbNanos / 1e9).put("backend_status", 200)
                .put("query_bytes", bytes).put("max_query_bytes", maxBytes);
        return result;
    }
}
