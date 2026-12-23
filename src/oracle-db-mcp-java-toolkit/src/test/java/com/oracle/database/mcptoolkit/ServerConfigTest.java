/*
 ** Oracle Database MCP Toolkit version 1.0.0
 **
 ** Copyright (c) 2026 Oracle and/or its affiliates.
 ** Licensed under the Universal Permissive License v 1.0 as shown at https://oss.oracle.com/licenses/upl/
 */

package com.oracle.database.mcptoolkit;

import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertSame;

import com.oracle.database.mcptoolkit.config.ConfigRoot;
import com.oracle.database.mcptoolkit.config.DataSourceConfig;
import com.oracle.database.mcptoolkit.config.RuntimeConfigRoot;
import java.util.Map;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

class ServerConfigTest {
  @AfterEach
  void resetRuntimeConfiguration() {
    LoadedConstants.initialize(null);
    ServerConfig.defaultSourceName = null;
  }

  @Test
  void keepsNamedYamlSourceSeparateWhenNoYamlDefaultIsSelected() {
    LoadedConstants.initialize(RuntimeConfigRoot.fromProperties(Map.of(
        "toolSelection.enabled", "read-query",
        "database.url", "jdbc:oracle:thin:@application-db",
        "database.user", "application-user",
        "database.password", "application-password")));
    DataSourceConfig reporting = new DataSourceConfig();
    reporting.url = "jdbc:oracle:thin:@reporting-db";
    reporting.user = "reporting-user";
    reporting.password = "reporting-password";
    ConfigRoot configRoot = new ConfigRoot();
    configRoot.dataSources = Map.of("reporting", reporting);

    ServerConfig config = ServerConfig.fromSystemPropertiesAndYaml(configRoot, null);

    assertNull(ServerConfig.defaultSourceName);
    assertEquals("jdbc:oracle:thin:@application-db", config.dbUrl);
    assertSame(reporting, config.sources.get("reporting"));
  }
}
