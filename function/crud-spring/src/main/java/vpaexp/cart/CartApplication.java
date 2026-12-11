package vpaexp.cart;

import org.apache.catalina.connector.Connector;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.web.embedded.tomcat.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.context.annotation.Bean;

@SpringBootApplication
public class CartApplication {
    public static void main(String[] args) {
        SpringApplication.run(CartApplication.class, args);
    }

    @Bean
    WebServerFactoryCustomizer<TomcatServletWebServerFactory> ports() {
        return server -> {
            server.setPort(Integer.parseInt(System.getenv().getOrDefault("PORT", "8080")));
            Connector health = new Connector(TomcatServletWebServerFactory.DEFAULT_PROTOCOL);
            health.setPort(Integer.parseInt(System.getenv().getOrDefault("HEALTH_PORT", "8081")));
            server.addAdditionalTomcatConnectors(health);
        };
    }
}
