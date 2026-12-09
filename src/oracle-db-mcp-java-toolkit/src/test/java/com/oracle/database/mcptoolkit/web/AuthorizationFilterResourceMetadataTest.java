/*
 ** Copyright (c) 2026 Oracle and/or its affiliates.
 ** Licensed under the Universal Permissive License v 1.0 as shown at https://oss.oracle.com/licenses/upl/
 */
package com.oracle.database.mcptoolkit.web;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.oracle.database.mcptoolkit.LoadedConstants;
import com.oracle.database.mcptoolkit.config.RuntimeConfigRoot;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.lang.reflect.Proxy;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.yaml.snakeyaml.Yaml;

import static org.junit.jupiter.api.Assertions.*;

class AuthorizationFilterResourceMetadataTest {
  private static final String YAML_URL = "https://yaml.example.test/.well-known/oauth-protected-resource/app/mcp";
  private static final String JVM_URL = "https://jvm.example.test/.well-known/oauth-protected-resource/app/mcp";

  @ParameterizedTest
  @ValueSource(booleans = {false, true})
  void challengesWithYamlUrlUnlessOverriddenByJvm(boolean override) throws Exception {
    // Each filter loads static configuration once at startup.
    List<String> command = new ArrayList<>(List.of(Path.of(System.getProperty("java.home"), "bin", "java").toString()));
    if (override) command.add("-Dmcp.oauth.resourceMetadataUrl=" + JVM_URL);
    command.addAll(List.of("-cp", System.getProperty("surefire.test.class.path", System.getProperty("java.class.path")),
        getClass().getName(), override ? JVM_URL : YAML_URL));
    Process child = new ProcessBuilder(command).inheritIO().start();
    try {
      assertTrue(child.waitFor(20, TimeUnit.SECONDS), "Filter probe timed out");
      assertEquals(0, child.exitValue(), "Filter probe failed");
    } finally {
      if (child.isAlive()) {
        child.destroyForcibly();
        assertTrue(child.waitFor(5, TimeUnit.SECONDS), "Filter probe did not stop");
      }
    }
  }

  public static void main(String[] args) throws Exception {
    LoadedConstants.initialize(RuntimeConfigRoot.fromYaml(new Yaml().load("""
        userAuth:
          enabled: true
          tokenValidation:
            mode: jwt
            jwt:
              issuer: https://issuer.example.test
              jwksUri: https://issuer.example.test/jwks
              audience: test
        mcp:
          oauth:
            resourceUrl: https://yaml.example.test/app/mcp
            resourceMetadataUrl: %s
        """.formatted(YAML_URL))));
    ClassLoader loader = AuthorizationFilterResourceMetadataTest.class.getClassLoader();
    HttpServletRequest request = (HttpServletRequest) Proxy.newProxyInstance(loader,
        new Class<?>[]{HttpServletRequest.class}, (proxy, method, params) -> switch (method.getName()) {
          case "getHeader" -> null;
          case "getScheme" -> "http";
          case "getServerName" -> "localhost";
          case "getServerPort" -> 8080;
          default -> throw new UnsupportedOperationException(method.getName());
        });
    Map<String, String> headers = new HashMap<>();
    StringWriter body = new StringWriter();
    int[] status = {0};
    HttpServletResponse response = (HttpServletResponse) Proxy.newProxyInstance(loader,
        new Class<?>[]{HttpServletResponse.class}, (proxy, method, params) -> switch (method.getName()) {
          case "setStatus" -> { status[0] = (int) params[0]; yield null; }
          case "setHeader" -> { headers.put((String) params[0], (String) params[1]); yield null; }
          case "getWriter" -> new PrintWriter(body);
          default -> throw new UnsupportedOperationException(method.getName());
        });
    new AuthorizationFilter().doFilter(request, response, (req, res) -> fail("Expected a challenge"));
    String challenge = headers.get("WWW-Authenticate");
    assertAll(
        () -> assertEquals(401, status[0]),
        () -> assertTrue(challenge.contains("resource_metadata=\"" + args[0] + "\""), challenge),
        () -> assertEquals(args[0], new ObjectMapper().readTree(body.toString()).path("resource_metadata").asText()));
  }
}
