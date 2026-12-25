/*
 ** Oracle Database MCP Toolkit version 1.0.0
 **
 ** Copyright (c) 2026 Oracle and/or its affiliates.
 ** Licensed under the Universal Permissive License v 1.0 as shown at https://oss.oracle.com/licenses/upl/
 */

package com.oracle.database.mcptoolkit.spring;

import static org.assertj.core.api.Assertions.assertThat;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import org.springframework.beans.factory.annotation.Value;
import org.junit.jupiter.api.Test;
import org.springframework.boot.SpringBootConfiguration;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceAutoConfiguration;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.SpringBootTest.WebEnvironment;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.TestPropertySource;

@SpringBootTest(
  classes = OracleMcpAuthenticatedHttpIntegrationTest.TestApplication.class,
  webEnvironment = WebEnvironment.RANDOM_PORT)
@TestPropertySource(properties = {
  "oracle.mcp.enabled=true",
  "oracle.mcp.settings.toolSelection.enabled=log-analyzer",
  "oracle.mcp.settings.userAuth.enabled=true",
  "oracle.mcp.settings.userAuth.authorizationServer=https://identity.example.test",
  "oracle.mcp.settings.userAuth.openIdDiscoveryRedirectEnabled=true",
  "oracle.mcp.settings.userAuth.tokenValidation.mode=jwt",
  "oracle.mcp.settings.userAuth.tokenValidation.jwt.issuer=https://identity.example.test/issuer",
  "oracle.mcp.settings.userAuth.tokenValidation.jwt.jwksUri=https://identity.example.test/keys",
  "oracle.mcp.settings.userAuth.tokenValidation.jwt.audience=oracle-db-mcp"
})
class OracleMcpAuthenticatedHttpIntegrationTest {
  private static final HttpClient CLIENT = HttpClient.newHttpClient();

  @Value("${local.server.port}")
  private int port;

  @Test
  void securesMcpAndPublishesDiscoveryMetadata() throws Exception {
    HttpResponse<String> mcp = CLIENT.send(HttpRequest.newBuilder(uri("/mcp"))
      .POST(HttpRequest.BodyPublishers.ofString("{}"))
      .build(), HttpResponse.BodyHandlers.ofString());

    assertThat(mcp.statusCode()).isEqualTo(401);
    assertThat(mcp.headers().firstValue("WWW-Authenticate")).hasValueSatisfying(value ->
      assertThat(value).contains("/.well-known/oauth-protected-resource"));

    HttpResponse<String> resourceMetadata = CLIENT.send(HttpRequest.newBuilder(
      uri("/.well-known/oauth-protected-resource")).GET().build(), HttpResponse.BodyHandlers.ofString());
    assertThat(resourceMetadata.statusCode()).isEqualTo(200);
    assertThat(resourceMetadata.body()).contains("http://localhost:" + port + "/mcp")
      .contains("\"authorization_servers\":[\"http://localhost:" + port + "\"]");

    HttpResponse<String> authorizationMetadata = CLIENT.send(HttpRequest.newBuilder(
      uri("/.well-known/oauth-authorization-server")).GET().build(), HttpResponse.BodyHandlers.ofString());
    assertThat(authorizationMetadata.statusCode()).isEqualTo(302);
    assertThat(authorizationMetadata.headers().firstValue("Location"))
      .hasValue("https://identity.example.test/.well-known/openid-configuration");
  }

  private URI uri(String path) {
    return URI.create("http://localhost:" + port + path);
  }

  @SpringBootConfiguration
  @EnableAutoConfiguration(exclude = DataSourceAutoConfiguration.class)
  @Import(OracleMcpAutoConfiguration.class)
  static class TestApplication {}
}
