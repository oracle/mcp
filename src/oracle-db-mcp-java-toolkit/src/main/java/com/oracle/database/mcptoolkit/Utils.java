/*
 ** Oracle Database MCP Toolkit version 1.0.0
 **
 ** Copyright (c) 2025 Oracle and/or its affiliates.
 ** Licensed under the Universal Permissive License v 1.0 as shown at https://oss.oracle.com/licenses/upl/
 */

package com.oracle.database.mcptoolkit;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.oracle.database.mcptoolkit.config.ConfigRoot;
import com.oracle.database.mcptoolkit.config.DataSourceConfig;
import com.oracle.database.mcptoolkit.config.RuntimeConfigRoot;
import com.oracle.database.mcptoolkit.config.ToolConfig;
import com.oracle.database.mcptoolkit.config.ToolParameterConfig;
import com.oracle.database.mcptoolkit.oauth.EndUserSecurityContextHolder;
import com.oracle.database.mcptoolkit.tools.*;
import io.modelcontextprotocol.server.McpServerFeatures;
import io.modelcontextprotocol.server.McpSyncServer;
import io.modelcontextprotocol.spec.McpSchema;
import org.yaml.snakeyaml.Yaml;
import oracle.ucp.jdbc.PoolDataSource;
import oracle.ucp.jdbc.PoolDataSourceFactory;

import javax.sql.DataSource;
import java.io.IOException;
import java.io.Reader;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.Provider;
import java.security.Security;
import java.sql.Clob;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.logging.Level;
import java.util.logging.Logger;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import java.lang.reflect.Field;

/**
 * Utility class for managing Oracle database connections and
 * executing SQL operations.
 *
 * <p>Provides methods for connection pooling (using Oracle UCP),
 * executing queries, converting results to JSON, and safely handling
 * database identifiers.
 *
 * <p>The connection pool uses minimal settings (1 connection).
 */
public class Utils {
  public static McpSchema.JsonSchema jsonSchema(String schema) {
    try {
      return new ObjectMapper().readValue(schema, McpSchema.JsonSchema.class);
    } catch (IOException e) {
      throw new IllegalArgumentException("Invalid tool input schema", e);
    }
  }
  private static final Logger LOG = Logger.getLogger(Utils.class.getName());
  private static final Pattern SAFE_IDENT = Pattern.compile("[A-Za-z0-9_$.#]+");

  private static final Map<String, DataSource> dataSources = new ConcurrentHashMap<>();
  private static volatile DataSource defaultDataSource;
  private static volatile boolean applicationDefaultDataSource;

  public static final Set<String> customToolNames = new HashSet<>();
  private static final Map<String, String> customToolSignatures = new ConcurrentHashMap<>();

  /**
   * <p>
   *   Returns the list of all available tools for this server.
   * </p>
   */
  public static List<McpServerFeatures.SyncToolSpecification> getSyncToolSpecifications(ServerConfig config) {
    // Clear custom tool names at startup in case of restart
    synchronized (customToolNames) {
      customToolNames.clear();
      customToolSignatures.clear();
    }

    List<McpServerFeatures.SyncToolSpecification> enabledSpecs = new ArrayList<>();

    List<McpServerFeatures.SyncToolSpecification> specs = LogAnalyzerTools.getTools();
    for (McpServerFeatures.SyncToolSpecification spec : specs) {
      String toolName = spec.tool().name();
      if (isToolEnabled(config, toolName)) {
        enabledSpecs.add(spec);
      }
    }

    // RAG tools
    List<McpServerFeatures.SyncToolSpecification> ragSpecs = RagTools.getTools(config);
    for (McpServerFeatures.SyncToolSpecification spec : ragSpecs) {
      String toolName = spec.tool().name();
      if (isToolEnabled(config, toolName)) {
        enabledSpecs.add(spec);
      }
    }

    // Database Operator tools
    List<McpServerFeatures.SyncToolSpecification> dbOperatorSpecs = DatabaseOperatorTools.getTools(config);
    for (McpServerFeatures.SyncToolSpecification spec : dbOperatorSpecs) {
      String toolName = spec.tool().name();
      if (isToolEnabled(config, toolName)) {
        enabledSpecs.add(spec);
      }
    }

    // MCP Admin tools
    List<McpServerFeatures.SyncToolSpecification> mcpAdminSpecs = McpAdminTools.getTools(config);
    for (McpServerFeatures.SyncToolSpecification spec : mcpAdminSpecs) {
      String toolName = spec.tool().name();
      if (isToolEnabled(config, toolName)) {
        enabledSpecs.add(spec);
      }
    }

    // ---------- Dynamically Added Tools ----------
    if (config.tools != null) {
      for (Map.Entry<String, ToolConfig> entry : config.tools.entrySet()) {
        String name = entry.getKey();
        ToolConfig tc = entry.getValue();
        if (tc == null) {
          LOG.warning("Skipping invalid custom tool '" + name + "': Tool definition is required.");
          continue;
        }
        if (tc != null && (tc.name == null || tc.name.isBlank())) {
          tc.name = name;
        }
        if (!isToolEnabled(config, tc.name)) continue;
        CustomToolPolicy.ValidationResult validation = CustomToolPolicy.validateForRuntime(name, tc, config);
        if (!validation.valid()) {
          LOG.warning("Skipping invalid custom tool '" + name + "': " + validation.message());
          continue;
        }
        enabledSpecs.add(makeSyncToolSpecification(tc, config));
        String sig = computeSignature(tc);
        synchronized (customToolNames) {
          customToolNames.add(tc.name);
          customToolSignatures.put(tc.name, sig);
        }
      }
    }
    return enabledSpecs;
  }

  private static String computeSignature(ToolConfig tc) {
    StringBuilder sb = new StringBuilder();
    sb.append(nullToEmpty(tc.name)).append('|')
      .append(nullToEmpty(tc.dataSource)).append('|')
      .append(nullToEmpty(tc.description)).append('|')
      .append(nullToEmpty(tc.statement)).append('|');
    if (tc.parameters != null) {
      for (ToolParameterConfig p : tc.parameters) {
        if (p == null) continue;
        sb.append(nullToEmpty(p.name)).append(':')
          .append(nullToEmpty(p.type)).append(':')
          .append(nullToEmpty(p.description)).append(':')
          .append(p.required).append(';');
      }
    }
    return sb.toString();
  }

  private static String nullToEmpty(String s) { return s == null ? "" : s; }

  /**
   * Unregister a custom tool from local in-memory registries so runtime removal stays consistent.
   */
  public static void unregisterCustomToolLocally(String name) {
    if (name == null) return;
    synchronized (customToolNames) {
      customToolNames.remove(name);
      try {
        // Remove signature if present; safe even if missing
        Field f = Utils.class.getDeclaredField("customToolSignatures");
        f.setAccessible(true);
        @SuppressWarnings("unchecked")
        Map<String, String> sigs = (java.util.Map<String, String>) f.get(null);
        sigs.remove(name);
      } catch (Throwable ignored) {}
    }
  }


  private static McpServerFeatures.SyncToolSpecification makeSyncToolSpecification(ToolConfig tc, ServerConfig config) {
    return McpServerFeatures.SyncToolSpecification.builder()
        .tool(McpSchema.Tool.builder()
            .name(tc.name)
            .title(tc.name)
            .description(tc.description)
            .inputSchema(jsonSchema(tc.buildInputSchemaJson()))
            .build()
        )
        .callHandler((exchange, callReq) -> tryCall(() -> {
          try (Connection c = openConnection(config, tc.dataSource)) {
            PreparedStatement ps = c.prepareStatement(tc.statement);
            int paramIdx = 1;
            if (tc.parameters != null) {
              for (ToolParameterConfig param : tc.parameters) {
                Object argVal = callReq.arguments().get(param.name);
                ps.setObject(paramIdx++, argVal);
              }
            }
            if (tc.statement.trim().toLowerCase().startsWith("select")) {
              ResultSet rs = ps.executeQuery();
              List<Map<String, Object>> rows = rsToList(rs);
              return McpSchema.CallToolResult.builder()
                  .structuredContent(Map.of("rows", rows, "rowCount", rows.size()))
                  .addTextContent(new ObjectMapper().writeValueAsString(rows))
                  .build();
            } else {
              int n = ps.executeUpdate();
              return McpSchema.CallToolResult.builder()
                  .structuredContent(Map.of("updateCount", n))
                  .addTextContent("{\"updateCount\":" + n + "}")
                  .build();
            }
          }
        }))
        .build();
  }

  /**
   * Incrementally apply YAML tool changes: add new tools, update changed ones, and do NOT remove tools
   * that are not present in the new config.
   */
  public static void reloadCustomTools(McpSyncServer server, ServerConfig config) {
    synchronized (customToolNames) {
      if (config.tools != null) {
        for (Map.Entry<String, ToolConfig> entry : config.tools.entrySet()) {
          String name = entry.getKey();
          ToolConfig tc = entry.getValue();
          if (tc == null) {
            LOG.warning("Skipping invalid custom tool '" + name + "': Tool definition is required.");
            continue;
          }
          if (tc != null && (tc.name == null || tc.name.isBlank())) {
            tc.name = name;
          }
          if (!isToolEnabled(config, name)) {
            continue;
          }
          CustomToolPolicy.ValidationResult validation = CustomToolPolicy.validateForRuntime(name, tc, config);
          if (!validation.valid()) {
            String message = "Skipping invalid custom tool '" + name + "': " + validation.message();
            if (customToolNames.contains(name)) {
              message += " Existing runtime tool remains active.";
            }
            LOG.warning(message);
            continue;
          }
          String newSig = computeSignature(tc);

          if (!customToolNames.contains(name)) {
            server.addTool(makeSyncToolSpecification(tc, config));
            customToolNames.add(name);
            customToolSignatures.put(name, newSig);
          } else {
            String oldSig = customToolSignatures.get(name);
            if (oldSig == null || !oldSig.equals(newSig)) {
              try {
                server.removeTool(name);
              } catch (Exception ex) {
                LOG.info(() -> "Failed to remove tool for update: " + name + ". Exception: " + ex);
              }
              server.addTool(makeSyncToolSpecification(tc, config));
              customToolSignatures.put(name, newSig);
            } else {
              LOG.info(() -> "Tool unchanged (skipped): " + name);
            }
          }
        }
      }
      // Intentionally do not remove tools absent from the new config
    }
  }

  public static String getOrDefault(Object v, String def) {
    if (v == null) return def;
    String s = v.toString().trim();
    return s.isEmpty() ? def : s;
  }

  /**
   * Loads the server configuration from a YAML file specified by the <code>configFile</code> system property.
   * If the file cannot be read or parsed, falls back to using only system properties.
   * Also initializes tool names for dynamic tool entries.
   *
   * @return the loaded and initialized {@link ServerConfig} instance.
   */
  static ServerConfig loadConfig() {
    return loadConfig(true);
  }

  static ServerConfig loadConfig(boolean selectYamlDefaultSource) {
    ServerConfig config;
    String configFilePath = LoadedConstants.CONFIG_FILE;
    ConfigRoot yamlConfig = null;
    try {
      try (Reader reader = Files.newBufferedReader(Paths.get(configFilePath))) {
        Yaml yaml = new Yaml();
        yamlConfig = yaml.loadAs(reader, ConfigRoot.class);
      }
    } catch (NullPointerException ignored) {
      LOG.info("YAML config file is not specified. Using values from system properties.");
    } catch (Exception e) {
      LOG.log(Level.SEVERE, e.getMessage(), e);
    }
    if (yamlConfig == null) {
      config = ServerConfig.fromSystemProperties();
    } else {
      String defaultSourceKey = selectYamlDefaultSource && yamlConfig.dataSources != null
          ? yamlConfig.dataSources.keySet().stream().findFirst().orElse(null)
          : null;
      config = ServerConfig.fromSystemPropertiesAndYaml(yamlConfig, defaultSourceKey);
    }
    return config;
  }

  /**
   * Loads runtime settings from the YAML file specified by {@code runtimeConfigFile}.
   * The legacy {@code configFile} remains dedicated to datasources and custom tools.
   *
   * @return parsed runtime configuration, or {@code null} when none was supplied
   */
  static RuntimeConfigRoot loadRuntimeConfig() {
    return loadRuntimeConfig(LoadedConstants.RUNTIME_CONFIG_FILE);
  }

  static RuntimeConfigRoot loadRuntimeConfig(String runtimeConfigFilePath) {
    if (runtimeConfigFilePath == null || runtimeConfigFilePath.isBlank()) {
      LOG.info("Runtime config file is not specified. Using values from system properties.");
      return null;
    }
    try (Reader reader = Files.newBufferedReader(Paths.get(runtimeConfigFilePath))) {
      Object parsedYaml = new Yaml().load(reader);
      if (parsedYaml != null && !(parsedYaml instanceof Map<?, ?>)) {
        throw new IllegalArgumentException("Runtime config root must be a YAML mapping");
      }
      RuntimeConfigRoot runtimeConfig = RuntimeConfigRoot.fromYaml((Map<?, ?>) parsedYaml);
      if (runtimeConfig != null) runtimeConfig.substituteEnvVars();
      return runtimeConfig;
    } catch (Exception e) {
      LOG.log(Level.SEVERE, "Unable to load runtime config file: " + runtimeConfigFilePath, e);
      throw new IllegalStateException("Unable to load runtime config file: " + runtimeConfigFilePath, e);
    }
  }

/**
   * Acquires a JDBC connection from the active data source.
   *
   * @param cfg server configuration
   * @param sourceName database source
   * @return open JDBC connection
   * @throws SQLException on acquisition failure
   */
  public static Connection openConnection(ServerConfig cfg, String sourceName) throws SQLException {
    return getOrCreateDataSource(cfg, sourceName).getConnection();
  }

  /** Supplies an application-managed default data source before toolkit tools are created. */
  public static synchronized void setDefaultDataSource(DataSource dataSource) {
    if (dataSource == null) throw new IllegalArgumentException("dataSource must not be null");
    if (defaultDataSource != null && defaultDataSource != dataSource) {
      throw new IllegalStateException("The toolkit default data source has already been initialized");
    }
    if (LoadedConstants.DEEPSEC_ENABLED && dataSource instanceof PoolDataSource poolDataSource) {
      try {
        poolDataSource.setConnectionProperty(
          "oracle.jdbc.provider.endUserSecurityContext",
          new EndUserSecurityContextHolder().getName());
      } catch (SQLException e) {
        throw new IllegalStateException("Unable to configure the supplied UCP data source for DeepSec", e);
      }
    }
    defaultDataSource = dataSource;
    applicationDefaultDataSource = true;
  }

  /** Returns whether an embedding application has supplied the default data source. */
  public static boolean hasDefaultDataSource() {
    return defaultDataSource != null;
  }

  /** Returns whether the default data source was supplied by an embedding application. */
  public static boolean hasApplicationDefaultDataSource() {
    return applicationDefaultDataSource;
  }

  /**
   * Lazily initializes and returns a UCP {@link PoolDataSource} for the given source,
   * using values from {@link ServerConfig}. Each source gets its own minimal pool.
   *
   * @param cfg        the server configuration
   * @param sourceName the name of the source; if null, uses the default source
   * @return a {@link DataSource} for the specified source
   * @throws SQLException if creation or configuration fails
   */  
  private static DataSource getOrCreateDataSource(ServerConfig cfg, String sourceName) throws SQLException {
    if (sourceName == null || sourceName.equals(ServerConfig.defaultSourceName)) {
      if (defaultDataSource != null) return defaultDataSource;
      synchronized (Utils.class) {
        if (defaultDataSource != null) return defaultDataSource;
        defaultDataSource = createDataSource(cfg.dbUrl, cfg.dbUser, cfg.dbPassword);
        return defaultDataSource;
      }
    } else {
      return dataSources.computeIfAbsent(sourceName, name -> {
        try {
          DataSourceConfig src = (cfg.sources != null) ? cfg.sources.get(name) : null;
          if (src == null) throw new IllegalArgumentException("Unknown source: " + name);
          return createDataSource(src.toJdbcUrl(), src.user, src.getPasswordChars());
        } catch (SQLException ex) {
          throw new RuntimeException(ex);
        }
      });
    }
  }

  private static DataSource createDataSource(String url, String user, char[] password) throws SQLException {
    PoolDataSource pds = PoolDataSourceFactory.getPoolDataSource();
    pds.setConnectionFactoryClassName("oracle.jdbc.pool.OracleDataSource");
    pds.setURL(url);
    if (user != null) pds.setUser(user);
    if (password != null) pds.setPassword(new String(password));
    pds.setInitialPoolSize(1);
    pds.setMinPoolSize(1);
    pds.setConnectionWaitTimeout(10);
    pds.setConnectionProperty("remarksReporting", "true");
    pds.setConnectionProperty("oracle.jdbc.vectorDefaultGetObjectType", "double[]");
    pds.setConnectionProperty("oracle.jdbc.jsonDefaultGetObjectType", "java.lang.String");
    pds.setConnectionProperty("oracle.net.keepAlive", "true");
    if (LoadedConstants.DEEPSEC_ENABLED) {
      pds.setConnectionProperty(
              "oracle.jdbc.provider.endUserSecurityContext",
              new EndUserSecurityContextHolder().getName());
    }
    pds.setValidateConnectionOnBorrow(true);
    return pds;
  }

  /**
   * <p>
   *   Executes the provided {@link LogAnalyzerTools.ThrowingSupplier ThrowingSupplier} action,
   *   which may throw an {@link Exception}, and returns the resulting {@link McpSchema.CallToolResult}.
   *   <br>
   *   If the action executes successfully, its {@link McpSchema.CallToolResult} is returned as-is.
   *   If any exception is thrown, this method returns a {@link McpSchema.CallToolResult}
   *   with the exception message added as {@link McpSchema.TextContent} and {@code isError} set to {@code true}.
   * </p>
   *
   * <p>
   *   This utility method provides standardized error handling and result formatting for methods that may throw exceptions,
   *   ensuring that errors are consistently reported back to the MCP server.
   * </p>
   *
   * @param action The supplier action to execute, which may throw an {@link Exception} and returns a {@link McpSchema.CallToolResult}.
   * @return The result of the supplier if successful, or an error {@link McpSchema.CallToolResult} if an exception occurs.
   */
  public static McpSchema.CallToolResult tryCall(ThrowingSupplier<McpSchema.CallToolResult> action) {
    try {
      return action.get();
    } catch (Exception e) {
      return McpSchema.CallToolResult.builder()
          .addTextContent("Unexpected: " + e.getMessage())
          .isError(true)
          .build();
    }
  }

  @FunctionalInterface
  public interface ThrowingSupplier<T> {
    T get() throws Exception;
  }

  /**
   * Loads external JARs from the directory given by
   * the system property {@code ojdbc.ext.dir} and makes them available
   * to the application at runtime.
   *
   * <p>Behavior:</p>
   * <ul>
   *   <li>If the property is missing/blank, does nothing.</li>
   *   <li>Recursively scans the directory for {@code .jar} files.</li>
   *   <li>Adds all found JARs to a temporary class loader and activates it.</li>
   *   <li>Logs basic problems (invalid dir, scan failures, no JARs found).</li>
   * </ul>
   *
   */
  static void installExternalExtensionsFromDir() {
    final String dir = LoadedConstants.OJDBC_EXT_DIR;
    if (dir == null || dir.isBlank()) {
      return;
    }

    final Path root = Paths.get(dir);
    if (!Files.isDirectory(root)) {
      LOG.warning("[oracle-db-mcp-toolkit] ojdbc.ext.dir is not a directory: " + dir);
      return;
    }
    final List<URL> jarUrls = new ArrayList<>();
    try (Stream<Path> walk = Files.walk(root)) {
      walk.filter(p -> Files.isRegularFile(p) && p.toString().toLowerCase(Locale.ROOT).endsWith(".jar"))
          .forEach(p -> {
            try {
              jarUrls.add(p.toUri().toURL());
            } catch (Exception e) {
              LOG.log(Level.WARNING, "[oracle-db-mcp-toolkit] Failed to add jar: " + p, e);
            }
          });
    } catch (Exception e) {
      LOG.log(Level.WARNING, "[oracle-db-mcp-toolkit] Failed to scan " + dir, e);
      return;
    }

    if (jarUrls.isEmpty()) {
      LOG.warning("[oracle-db-mcp-toolkit] No jars found under " + dir);
      return;
    }

    final ClassLoader previousTccl = Thread.currentThread().getContextClassLoader();
    final URLClassLoader ucl = new URLClassLoader(jarUrls.toArray(new URL[0]), previousTccl);
    Thread.currentThread().setContextClassLoader(ucl);

    try {
      Class<?> providerClass = Class.forName("oracle.security.pki.OraclePKIProvider", true, ucl);
      Provider provider = (Provider) providerClass.getDeclaredConstructor().newInstance();
      Security.addProvider(provider);
    } catch (Throwable ignored) {}

    Runtime.getRuntime().addShutdownHook(new Thread(() -> {
      try { Thread.currentThread().setContextClassLoader(previousTccl); } catch (Throwable ignored) {}
      try { ucl.close(); } catch (Throwable ignored) {}
    }));
  }

  /**
   * Converts a ResultSet into a list of maps (rows).
   *
   * @param rs a valid ResultSet
   * @return list of rows with column:value mapping
   * @throws SQLException if reading from ResultSet fails
   */
  public static List<Map<String, Object>> rsToList(ResultSet rs) throws SQLException {
    List<Map<String, Object>> out = new ArrayList<>();
    ResultSetMetaData md = rs.getMetaData();
    int cols = md.getColumnCount();
    while (rs.next()) {
      Map<String, Object> row = new LinkedHashMap<>();
      for (int i = 1; i <= cols; i++) {
        String colName = md.getColumnLabel(i);
        Object value = normalizeResultSetValueForJson(rs, i);
        row.put(colName, value);
      }
      out.add(row);
    }
    return out;
  }

  /**
   * Converts JDBC cell values into JSON-safe values for MCP responses.
   * Handles Oracle-specific wrappers (e.g., oracle.sql.TIMESTAMP) and CLOBs.
   *
   * @param rs the source {@link ResultSet}
   * @param colIndex the column index of the value to read from the current row
   * @return a JSON-safe value
   * @throws SQLException if JDBC access fails while reading or converting the value
   */
  private static Object normalizeResultSetValueForJson(ResultSet rs, int colIndex) throws SQLException {
    Object value = rs.getObject(colIndex);
    if (value == null) {
      return null;
    }

    if (value instanceof Clob clob) {
      return clobToString(clob);
    }

    if (value instanceof Timestamp ts) {
      return ts.toString();
    }

    String className = value.getClass().getName();
    if ("oracle.sql.TIMESTAMP".equals(className)) {
      Timestamp ts = rs.getTimestamp(colIndex);
      return ts != null ? ts.toString() : null;
    }

    return value;
  }

  /**
   * Safely converts a CLOB to String.
   */
  private static String clobToString(Clob clob) throws SQLException {
    if (clob == null)
      return null;
    StringBuilder sb = new StringBuilder();
    try (Reader reader = clob.getCharacterStream()) {
      char[] buf = new char[4096];
      int len;
      while ((len = reader.read(buf)) != -1) {
        sb.append(buf, 0, len);
      }
    } catch (IOException e) {
      throw new SQLException("Failed to read CLOB", e);
    }
    return sb.toString();
  }

  private static boolean isToolEnabled(ServerConfig config, String toolName) {
    return ServerConfig.isToolEnabled(config, toolName);
  }

  /**
   * Checks if the provided SQL looks like a SELECT.
   *
   * @param sql the SQL string
   * @return true if it begins with "SELECT" (case-insensitive)
   */
  public static boolean looksSelect(String sql) {
    return sql != null && sql.trim().regionMatches(true, 0, "SELECT", 0, 6);
  }

  /**
   * DDL detector (CREATE/ALTER/DROP/TRUNCATE/RENAME/COMMENT/GRANT/REVOKE).
   * Used to block DDL inside user-managed transactions.
   */
  public static boolean isDdl(String sql) {
    if (sql == null) return false;
    String s = sql.trim().toUpperCase();
    return s.startsWith("CREATE ")
            || s.startsWith("ALTER ")
            || s.startsWith("DROP ")
            || s.startsWith("TRUNCATE ")
            || s.startsWith("RENAME ")
            || s.startsWith("COMMENT ")
            || s.startsWith("GRANT ")
            || s.startsWith("REVOKE ");
  }

  /**
   * Escapes and quotes a potentially unsafe identifier for SQL use.
   *
   * @param ident identifier to quote
   * @return a quoted or validated identifier
   */
  public static String quoteIdent(String ident) {
    if (ident == null) throw new IllegalArgumentException("identifier is null");
    String s = ident.trim();
    if (!SAFE_IDENT.matcher(s).matches()) {
      return "\"" + s.replace("\"", "\"\"") + "\"";
    }
    return s;
  }




}
