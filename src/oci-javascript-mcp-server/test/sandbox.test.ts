/*
 * Copyright (c) 2026, Oracle and/or its affiliates.
 * Licensed under the Universal Permissive License v1.0 as shown at
 * https://oss.oracle.com/licenses/upl.
 */

import assert from "node:assert/strict";
import childProcess from "node:child_process";
import { EventEmitter } from "node:events";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PassThrough } from "node:stream";
import test, { type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { Server, ServerCredentials } from "@grpc/grpc-js";
import { PodmanIsolationProvider } from "../src/isolation/podman.ts";
import { RUNNER_SERVICE, RunnerClient } from "../src/grpc.ts";
import type { RunnerServer } from "../src/generated/runner.ts";
import { MAX_CODE_BYTES, MAX_STDERR_BYTES, MAX_STDOUT_BYTES } from "../src/sandbox-common.ts";
import { runJavaScriptInIsolate } from "../src/sandbox-isolate.ts";
import { runJavaScript as runJavaScriptWithProvider } from "../src/sandbox.ts";
import { createOciSdkHostRpc } from "../src/oci-host.ts";
import { executionToolResult, RUN_JAVASCRIPT_TOOL } from "../src/tool-contracts.ts";
import type {
  HostRpcRequest,
  IsolationProvider,
  IsolationRunOptions,
  Json,
  JsonObject,
  OciReflectionManifest,
  SandboxResult
} from "../src/types.ts";

const TEST_PODMAN_PROVIDER = new PodmanIsolationProvider({
  cliPath: fileURLToPath(new URL("./fake-podman.ts", import.meta.url)),
  image: "test-runner:dev"
});

type RunOptions = Parameters<typeof runJavaScriptWithProvider>[1];
type TestRunOptions = Omit<RunOptions, "isolationProvider"> & {
  isolationProvider?: IsolationProvider;
};

function runJavaScript(code: string, options: TestRunOptions): Promise<SandboxResult> {
  return runJavaScriptWithProvider(code, {
    ...options,
    isolationProvider: options.isolationProvider ?? TEST_PODMAN_PROVIDER
  });
}

function testProvider(run: IsolationProvider["run"]): IsolationProvider {
  return { run };
}

function javascriptBlocks(text: string): string[] {
  return Array.from(text.matchAll(/```js\n([\s\S]*?)\n```/g), match => match[1]);
}

test("advertised and README canonical examples execute constructed clients with the default region", async () => {
  const readme = readFileSync(new URL("../README.md", import.meta.url), "utf8");
  const advertised = javascriptBlocks(RUN_JAVASCRIPT_TOOL.inputSchema.code.description!)[0];
  const documented = javascriptBlocks(readme).find(code => code.includes("listRegionSubscriptions"));
  assert.equal(documented, advertised);
  for (const code of [advertised, documented!]) {
    const calls: HostRpcRequest[] = [];
    const result = await runJavaScriptInIsolate(code, {
      deadlineMs: Date.now() + 5000, memoryLimitMb: 16, maxResultBytes: 1024,
      hostRpc: async (request): Promise<Json> => {
        const rpc = request as HostRpcRequest;
        calls.push(rpc);
        return { ok: true, value: rpc.operation === "config"
          ? { tenancyId: "ocid1.tenancy.oc1..example" }
          : { items: [{ regionName: "us-ashburn-1", ignored: true }, { regionName: "us-phoenix-1" }] } };
      }
    });
    assert.equal(result.error, null);
    assert.deepEqual(result.result, ["us-ashburn-1", "us-phoenix-1"]);
    assert.deepEqual(calls, [
      { binding: "oracle", namespace: "oci", operation: "config", payload: {} },
      { binding: "oracle", namespace: "oci", operation: "invoke", payload: {
        service: "identity", client: { name: "IdentityClient" }, operation: "listRegionSubscriptions",
        request: { tenancyId: "ocid1.tenancy.oc1..example" }
      } }
    ]);
  }
});

test("README pagination continues in fresh executions through an empty page and a final page", async () => {
  const source = javascriptBlocks(readFileSync(new URL("../README.md", import.meta.url), "utf8"))
    .find(code => code.includes("listCompartments"));
  assert.ok(source, "README must provide an executable one-page example");
  const fixtures: Array<{ page: string | undefined; response: JsonObject; expected: JsonObject }> = [
    { page: undefined, response: { items: [{ id: "first", name: "A", ignored: true }], opcNextPage: "page-2" },
      expected: { items: [{ id: "first", name: "A" }], nextPage: "page-2" } },
    { page: "page-2", response: { items: [], opcNextPage: "page-3" }, expected: { items: [], nextPage: "page-3" } },
    { page: "page-3", response: { items: [{ id: "last", name: "Z" }] },
      expected: { items: [{ id: "last", name: "Z" }], nextPage: null } }
  ];
  for (const { page, response, expected } of fixtures) {
    const calls: HostRpcRequest[] = [];
    const code = page === undefined ? source : source.replace("const page = undefined;", `const page = ${JSON.stringify(page)};`);
    const result = await runJavaScriptInIsolate(code, {
      deadlineMs: Date.now() + 5000, memoryLimitMb: 16, maxResultBytes: 1024,
      hostRpc: async (request): Promise<Json> => {
        const rpc = request as HostRpcRequest;
        calls.push(rpc);
        return { ok: true, value: rpc.operation === "config" ? { tenancyId: "ocid1.tenancy.oc1..example" } : response };
      }
    });
    assert.equal(result.error, null);
    assert.deepEqual(result.result, expected);
    assert.equal(calls.length, 2);
    assert.deepEqual(calls[1].payload, {
      service: "identity", client: { name: "IdentityClient", options: { region: "us-ashburn-1" } },
      operation: "listCompartments", request: {
        compartmentId: "ocid1.tenancy.oc1..example", limit: 25, sortBy: "NAME", sortOrder: "ASC",
        ...(page === undefined ? {} : { page })
      }
    });
  }
});

test("execution contracts distinguish host-response limits from final-result limits and retain completed mutations", async t => {
  const directory = mkdtempSync(join(tmpdir(), "oci-contract-sdk-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  writeFileSync(join(directory, "config"), "[DEFAULT]\n");
  const previous = { file: process.env.OCI_CONFIG_FILE, profile: process.env.OCI_CONFIG_PROFILE };
  t.after(() => {
    if (previous.file === undefined) delete process.env.OCI_CONFIG_FILE;
    else process.env.OCI_CONFIG_FILE = previous.file;
    if (previous.profile === undefined) delete process.env.OCI_CONFIG_PROFILE;
    else process.env.OCI_CONFIG_PROFILE = previous.profile;
  });
  process.env.OCI_CONFIG_FILE = join(directory, "config");
  process.env.OCI_CONFIG_PROFILE = "DEFAULT";
  const mutations: JsonObject[] = [];
  let listCalls = 0;
  class IdentityClient {
    async listCompartments(request: JsonObject) {
      listCalls += 1;
      return { items: [{ id: "example", details: "x".repeat(request.limit === 1 ? 1024 * 1024 : 8) }] };
    }
    async createCompartment(request: JsonObject) {
      mutations.push(request);
      return { compartment: { id: "created-example" } };
    }
    close() {}
  }
  const hostRpc = createOciSdkHostRpc(() => ({
    sdk: { ConfigFileAuthenticationDetailsProvider: class Provider {}, identity: { IdentityClient } }, common: {}
  }));
  const overResponse = await runJavaScript(`
    const client = new oci.identity.IdentityClient();
    const response = await client.listCompartments({ compartmentId: "example", limit: 1 });
    return response.items.map(item => item.id);
  `, { hostRpc, timeoutSeconds: 10 });
  assert.match(overResponse.error?.message ?? "", /exceeding response limit.*smaller limit/);
  assert.equal(executionToolResult(overResponse).isError, true);
  const overResult = await runJavaScript(`
    const client = new oci.identity.IdentityClient();
    await client.listCompartments({ compartmentId: "example", limit: 2 });
    return "x".repeat(1024 * 1024);
  `, { hostRpc, timeoutSeconds: 10 });
  assert.match(overResult.error?.message ?? "", /exceeding result limit/);
  assert.equal(executionToolResult(overResult).isError, true);
  assert.equal(listCalls, 2);
  const failedMutation = await runJavaScript(`
    const client = new oci.identity.IdentityClient();
    const response = await client.createCompartment({
      createCompartmentDetails: { compartmentId: "example", name: "example", description: "example" },
      opcRetryToken: "example-logical-request"
    });
    console.log(response.compartment.id);
    throw new Error("later script failure");
  `, { hostRpc, timeoutSeconds: 10 });
  assert.equal(failedMutation.error?.message, "later script failure");
  assert.match(failedMutation.stdout, /created-example/);
  assert.equal(executionToolResult(failedMutation).isError, true);
  assert.deepEqual(mutations, [{
    createCompartmentDetails: { compartmentId: "example", name: "example", description: "example" },
    opcRetryToken: "example-logical-request"
  }]);
});

test("provider startup and cleanup failures retain MCP execution error envelopes", async () => {
  for (const cleanup of [false, true]) {
    const result = await runJavaScript("return 42;", {
      hostRpc: async () => null,
      isolationProvider: testProvider(() => {
        if (!cleanup) throw new Error("private provider failure");
        return { result: Promise.resolve({ result: 42, error: null, stdout: "", stderr: "", exitCode: 0, timedOut: false }),
          async terminate() { throw new Error("private cleanup failure"); } };
      })
    });
    const response = executionToolResult(result);
    assert.equal(response.isError, true);
    assert.deepEqual(response.structuredContent, {
      result: null, error: { message: cleanup ? "isolation provider cleanup failed" : "isolation provider failed" },
      stdout: "", stderr: "", exit_code: 1, timed_out: false
    });
    assert.deepEqual(JSON.parse((response.content[0] as { text: string }).text), response.structuredContent);
  }
});

test("isolate preserves the remaining subsecond session deadline", async t => {
  let now = 1000;
  t.mock.method(Date, "now", () => now);
  const result = await runJavaScriptInIsolate("await oci.config(); 42", {
    deadlineMs: 1900,
    memoryLimitMb: 16,
    maxResultBytes: 1024,
    hostRpc: async () => {
      now = 1901;
      return { ok: true, value: {} };
    }
  });
  assert.equal(result.timedOut, true);
  assert.equal(result.exitCode, -1);
  assert.equal(result.result, null);
});

test("Podman cleanup deadline survives a backward wall-clock adjustment", async t => {
  const spawn = childProcess.spawn;
  const wallNow = Date.now.bind(Date);
  const elapsedNow = performance.now.bind(performance);
  let wallAdjustment = 0;
  let elapsedAdjustment = 0;
  t.mock.method(Date, "now", () => wallNow() + wallAdjustment);
  t.mock.method(performance, "now", () => elapsedNow() + elapsedAdjustment);

  let removalTimeout: number | undefined;
  let startingRemoval = false;
  const schedule = globalThis.setTimeout;
  t.mock.method(globalThis, "setTimeout", ((callback: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) => {
    if (startingRemoval) {
      removalTimeout = delay;
      startingRemoval = false;
    }
    return schedule(callback, delay, ...args);
  }) as typeof setTimeout);
  t.mock.method(childProcess, "spawn", (command: string, args: string[], options: childProcess.SpawnOptions) => {
    if (args[0] !== "rm" && !(args[0] === "network" && args[1] === "rm")) {
      return spawn(command, args, options);
    }
    const child = new EventEmitter();
    startingRemoval = args[0] === "network";
    queueMicrotask(() => {
      if (args[0] === "rm") {
        elapsedAdjustment += 4000;
        wallAdjustment -= 6000;
      } else {
        elapsedAdjustment += 2000;
      }
      child.emit("close", 0);
    });
    return child as childProcess.ChildProcess;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });

  const result = await runJavaScript("42", { hostRpc: async () => null });
  assert.ok(removalTimeout !== undefined && removalTimeout > 0 && removalTimeout <= 1000,
    `remaining network removal timeout: ${removalTimeout} ms`);
  assert.equal(result.error?.message, "isolation provider cleanup failed");
});

test("Podman cleanup waits for close after a signal error", async t => {
  const spawn = childProcess.spawn;
  const schedule = globalThis.setTimeout;
  let startingRemoval = false;
  let signalAttempts = 0;
  let closed = false;
  t.mock.method(globalThis, "setTimeout", ((callback: () => void, delay?: number, ...args: unknown[]) => {
    if (startingRemoval) {
      startingRemoval = false;
      return schedule(callback, 10, ...args);
    }
    return schedule(callback, delay, ...args);
  }) as typeof setTimeout);
  t.mock.method(childProcess, "spawn", (command: string, args: string[], options: childProcess.SpawnOptions) => {
    if (!(args[0] === "network" && args[1] === "rm")) return spawn(command, args, options);
    const child = new childProcess.ChildProcess();
    startingRemoval = true;
    const signalFails = () => {
      signalAttempts += 1;
      child.emit("error", new Error("signal failed"));
      schedule(() => { closed = true; child.emit("close", 1); }, 30);
      return false;
    };
    Object.defineProperty(child, "pid", { value: 12345 });
    if (process.platform === "win32") t.mock.method(child, "kill", signalFails);
    else {
      t.mock.method(child, "kill", () => false);
      t.mock.method(process, "kill", (pid: number) => {
        assert.equal(pid, -12345);
        return signalFails();
      });
    }
    queueMicrotask(() => child.emit("spawn"));
    return child;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });

  const result = await runJavaScript("42", { hostRpc: async () => null });
  assert.equal(result.error?.message, "isolation provider cleanup failed");
  assert.equal(signalAttempts, 1);
  assert.equal(closed, true, "command must close before the tool returns");
});

test("Podman provider rejects unsafe executable and image inputs", () => {
  assert.throws(() => new PodmanIsolationProvider({ cliPath: "" }), /CLI path is invalid/);
  assert.throws(
    () => new PodmanIsolationProvider({ image: "--privileged" }),
    /image is invalid/
  );
});

test("Podman network cleanup preserves the result when removal is slow", async t => {
  const spawn = childProcess.spawn;
  let removed = false;
  t.mock.method(childProcess, "spawn", (command: string, args: string[], options: childProcess.SpawnOptions) => {
    if (args[0] === "network" && (args[1] === "exists" || args[1] === "rm")) {
      const child = new childProcess.ChildProcess();
      t.mock.method(child, "kill", () => false);
      setTimeout(() => {
        if (args[1] === "rm") removed = true;
        child.emit("close", 0);
      }, args[1] === "exists" ? 3000 : 4000);
      return child;
    }
    return spawn(command, args, options);
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });

  const result = await runJavaScript("42", { timeoutSeconds: 10, hostRpc: async () => null });
  assert.equal(result.error, null);
  assert.equal(result.result, 42);
  assert.equal(removed, true);
});

function podmanVersionCommand(t: TestContext): childProcess.ChildProcess {
  const child = new childProcess.ChildProcess();
  t.mock.method(child, "kill", () => false);
  const stdout = new PassThrough();
  child.stdout = stdout;
  queueMicrotask(() => {
    stdout.end("podman version 6.1.0\n");
    child.emit("close", 0);
  });
  return child;
}

test("Podman removes the execution network even when creation reports failure", async t => {
  const spawn = t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") return podmanVersionCommand(t);
    const child = new EventEmitter();
    queueMicrotask(() => child.emit("close", args[1] === "create" ? 1 : 0));
    return child as childProcess.ChildProcess;
  });
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  const execution = new PodmanIsolationProvider().run("42", {
    deadlineMs: Date.now() + 10_000,
    signal: new AbortController().signal,
    hostRpc: async () => null
  });
  await assert.rejects(execution.result, /Podman command exited unsuccessfully/);
  await execution.terminate();
  const commands = spawn.mock.calls.map(call => call.arguments[1]);
  const network = commands[1].at(-1);
  assert.deepEqual(commands, [
    ["--version"],
    ["network", "create", "--internal", "--disable-dns", network],
    ["network", "rm", "--ignore", network]
  ]);
});

for (const scenario of [
  { name: "existing network", code: 0, fails: false },
  { name: "network in use", code: 2, fails: true },
  { name: "removal command failure", code: 125, fails: true }
] as const) {
  test(`Podman network cleanup: ${scenario.name}`, async t => {
    const spawn = t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
      if (args[0] === "--version") return podmanVersionCommand(t);
      const child = new EventEmitter();
      let code: number;
      if (args[0] === "network" && args[1] === "create") {
        code = 1;
      } else if (args[0] === "network" && args[1] === "rm") {
        code = scenario.code;
      } else {
        assert.fail(`unexpected command ${JSON.stringify(args)}`);
      }
      queueMicrotask(() => child.emit("close", code));
      return child as childProcess.ChildProcess;
    });
    syncBuiltinESMExports();
    t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
    const execution = new PodmanIsolationProvider().run("42", {
      deadlineMs: Date.now() + 10_000,
      signal: new AbortController().signal,
      hostRpc: async () => assert.fail("no OCI calls expected")
    });
    await assert.rejects(execution.result, /Podman command exited unsuccessfully/);
    if (scenario.fails) {
      await assert.rejects(execution.terminate(), /Podman command exited unsuccessfully/);
    } else {
      await Promise.all([execution.terminate(), execution.terminate()]);
    }
    const commands = spawn.mock.calls.map(call => call.arguments[1]);
    const network = commands[1].at(-1);
    assert.deepEqual(commands.slice(2), [["network", "rm", "--ignore", network]]);
  });
}

test("Podman cleanup deadline prevents later commands after its budget", async t => {
  let now = 1000;
  t.mock.method(performance, "now", () => now);
  let removeCalls = 0;
  t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") return podmanVersionCommand(t);
    const child = new EventEmitter();
    queueMicrotask(() => {
      if (args[1] === "create") child.emit("close", 1);
      else {
        if (args[1] === "rm") removeCalls += 1;
        child.emit("close", 0);
      }
    });
    return child as childProcess.ChildProcess;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  const execution = new PodmanIsolationProvider().run("42", {
    deadlineMs: Date.now() + 30_000,
    signal: new AbortController().signal,
    hostRpc: async () => assert.fail("no OCI calls expected")
  });
  await assert.rejects(execution.result, /Podman command exited unsuccessfully/);
  const cleanup = execution.terminate();
  now += 6000;
  await assert.rejects(cleanup, /Podman.*(?:timed out|deadline exceeded)/);
  assert.equal(removeCalls, 0);
});

test("Podman cleanup deadline waits for killed command close", async t => {
  const realSetTimeout = globalThis.setTimeout;
  const shortTimeout = ((callback: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) =>
    realSetTimeout(callback, delay !== undefined && delay >= 4900 && delay <= 5000 ? 10 : delay, ...args)
  ) as typeof setTimeout;
  t.mock.method(globalThis, "setTimeout", shortTimeout);
  let closed = false;
  let signalAttempts = 0;
  t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") return podmanVersionCommand(t);
    const child = new childProcess.ChildProcess();
    if (args[1] === "create") {
      t.mock.method(child, "kill", () => false);
      queueMicrotask(() => child.emit("close", 1));
    } else {
      const close = () => {
        signalAttempts += 1;
        realSetTimeout(() => { closed = true; child.emit("close", null, "SIGKILL"); }, 20);
        return true;
      };
      if (process.platform === "win32") t.mock.method(child, "kill", close);
      else {
        t.mock.method(child, "kill", () => false);
        Object.defineProperty(child, "pid", { value: 12345, configurable: true });
        t.mock.method(process, "kill", (pid: number, signal?: number | NodeJS.Signals) => {
          assert.equal(pid, -12345);
          assert.equal(signal, "SIGKILL");
          return close();
        });
      }
    }
    return child;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  const execution = new PodmanIsolationProvider().run("42", {
    deadlineMs: Date.now() + 30_000,
    signal: new AbortController().signal,
    hostRpc: async () => assert.fail("no OCI calls expected")
  });
  await assert.rejects(execution.result, /Podman command exited unsuccessfully/);
  await assert.rejects(execution.terminate(), /Podman.*(?:timed out|deadline exceeded)/);
  assert.equal(signalAttempts, 1);
  assert.equal(closed, true);
});

for (const scenario of ["early exit", "spawn error", "missing input", "cancel"] as const) {
  test(`Podman owns process and resource cleanup: ${scenario}`, { timeout: 5000 }, async t => {
    const controller = new AbortController();
    const runner = new childProcess.ChildProcess();
    runner.stdin = scenario === "missing input" ? null : new PassThrough();
    const kill = t.mock.method(runner, "kill", () => {
      Object.assign(runner, { signalCode: "SIGKILL" });
      queueMicrotask(() => runner.emit("close", null, "SIGKILL"));
      return true;
    });
    const spawn = t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
      if (args[0] === "--version") return podmanVersionCommand(t);
      if (args[0] === "run") {
        queueMicrotask(() => {
          if (scenario === "cancel") controller.abort();
          if (scenario === "spawn error") runner.emit("error", new Error("private runtime error"));
          if (scenario === "early exit" || scenario === "spawn error") {
            Object.assign(runner, { exitCode: 1 });
            runner.emit("close", 1, null);
          }
        });
        return runner;
      }
      const command = new EventEmitter();
      queueMicrotask(() => command.emit("close", 0));
      return command as childProcess.ChildProcess;
    });
    syncBuiltinESMExports();
    t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
    const execution = new PodmanIsolationProvider().run("42", {
      deadlineMs: Date.now() + 30_000,
      signal: controller.signal,
      hostRpc: async () => assert.fail("no OCI calls expected")
    });
    if (scenario === "cancel") {
      assert.equal((await execution.result).timedOut, true);
    } else {
      await assert.rejects(execution.result, /sandbox runner (exited|failed|input)/);
    }
    await Promise.all([execution.terminate(), execution.terminate()]);
    const commands = spawn.mock.calls.map(call => call.arguments[1]);
    const name = commands[1].at(-1);
    assert.deepEqual(commands.slice(-2), [
      ["rm", "--force", "--ignore", name],
      ["network", "rm", "--ignore", name]
    ]);
    assert.equal(commands.length, 5);
    assert.equal(kill.mock.callCount(), scenario === "missing input" || scenario === "cancel" ? 1 : 0);
  });
}

test("Podman removes resources when its run CLI never closes", { timeout: 5000 }, async t => {
  const runner = new childProcess.ChildProcess();
  runner.stdin = new PassThrough();
  const kill = t.mock.method(runner, "kill", () => true);
  let started!: () => void;
  const running = new Promise<void>(resolve => { started = resolve; });
  const spawn = t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") return podmanVersionCommand(t);
    if (args[0] === "run") {
      queueMicrotask(started);
      return runner;
    }
    const command = new EventEmitter();
    queueMicrotask(() => command.emit("close", 0));
    return command as childProcess.ChildProcess;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  const execution = new PodmanIsolationProvider().run("42", {
    deadlineMs: Date.now() + 30_000,
    signal: new AbortController().signal,
    hostRpc: async () => null
  });
  await running;
  await assert.rejects(execution.terminate(), /sandbox runner did not close/);
  const commands = spawn.mock.calls.map(call => call.arguments[1]);
  const name = commands[1].at(-1);
  assert.deepEqual(commands.slice(-2), [
    ["rm", "--force", "--ignore", name],
    ["network", "rm", "--ignore", name]
  ]);
  assert.equal(kill.mock.callCount(), 1);
});

test("Podman trusts gRPC status after receiving a result", { timeout: 5000 }, async t => {
  const runner = new childProcess.ChildProcess();
  t.mock.method(runner, "kill", () => false);
  runner.stdin = new PassThrough();
  const server = new Server();
  const handlers: RunnerServer = { session(call) {
    call.on("error", () => {});
    call.on("data", message => {
      if (message.execute) call.write({ result: {
        resultJson: Buffer.from("42"), errorJson: Buffer.from("null"),
        exitCode: 0, timedOut: false, stdoutUtf16le: Buffer.alloc(0), stderrUtf16le: Buffer.alloc(0)
      } });
    });
    call.on("end", () => {
      runner.emit("close", 0, null);
      setTimeout(() => call.end(), 10);
    });
  } };
  server.addService(RUNNER_SERVICE, handlers);
  let port = 0;
  let bootstrap = "";
  runner.stdin.on("data", chunk => { bootstrap += String(chunk); });
  const bound = new Promise<void>((resolve, reject) => runner.stdin!.on("end", () => {
    const tls = JSON.parse(bootstrap) as { clientCert: string; serverKey: string; serverCert: string };
    server.bindAsync(`127.0.0.1:${port}`, ServerCredentials.createSsl(
      Buffer.from(tls.clientCert),
      [{ private_key: Buffer.from(tls.serverKey), cert_chain: Buffer.from(tls.serverCert) }],
      true
    ), error => error ? reject(error) : resolve());
  }));
  const spawn = t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") return podmanVersionCommand(t);
    if (args[0] === "run") {
      port = Number(args[args.indexOf("--publish") + 1].split(":")[1]);
      return runner;
    }
    const command = new EventEmitter();
    queueMicrotask(() => command.emit("close", 0));
    return command as childProcess.ChildProcess;
  });
  syncBuiltinESMExports();
  t.after(() => { server.forceShutdown(); t.mock.restoreAll(); syncBuiltinESMExports(); });
  const execution = new PodmanIsolationProvider().run("42", {
    deadlineMs: Date.now() + 5000,
    signal: new AbortController().signal,
    hostRpc: async () => null
  });
  await bound;
  const result = await execution.result;
  await execution.terminate();
  assert.equal(result.result, 42);
  assert.equal(result.exitCode, 0);
  assert.equal(spawn.mock.callCount(), 5);
});

test("sandbox delegates execution through the selected isolation provider", async () => {
  const expected: SandboxResult = {
    result: 42,
    error: null,
    stdout: "",
    stderr: "",
    exitCode: 0,
    timedOut: false
  };
  const reflectionManifest: OciReflectionManifest = { services: {} };
  const hostRpc = async () => null;
  const calls: Array<{ code: string; options: IsolationRunOptions }> = [];
  let terminated = false;
  const provider = testProvider((code, options) => {
    calls.push({ code, options });
    return {
      result: Promise.resolve(expected),
      async terminate() {
        terminated = true;
      }
    };
  });

  const result = await runJavaScript("40 + 2;", {
    timeoutSeconds: 10,
    hostRpc,
    reflectionManifest,
    isolationProvider: provider
  });

  assert.equal(result, expected); // The transport already validated this result.
  assert.equal(terminated, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].code, "40 + 2;");
  assert.equal(calls[0].options.reflectionManifest, reflectionManifest);
  assert.notEqual(calls[0].options.hostRpc, hostRpc);
  assert.equal(calls[0].options.signal.aborted, true);
  assert(calls[0].options.deadlineMs > Date.now());
});

test("sandbox enforces the OCI call budget above isolation providers", async () => {
  let hostCalls = 0;
  const request: HostRpcRequest = {
    binding: "oracle",
    namespace: "oci",
    operation: "config",
    payload: {}
  };
  const provider = testProvider((_code, options) => ({
    result: (async (): Promise<SandboxResult> => {
      let finalRpcResult = null;
      for (let index = 0; index < 101; index += 1) {
        finalRpcResult = await options.hostRpc(request);
      }
      return {
        result: finalRpcResult,
        error: null,
        stdout: "",
        stderr: "",
        exitCode: 0,
        timedOut: false
      };
    })(),
    async terminate() {}
  }));

  const result = await runJavaScript("0;", {
    timeoutSeconds: 10,
    hostRpc: async () => {
      hostCalls += 1;
      return {};
    },
    isolationProvider: provider
  });

  assert.equal(hostCalls, 100);
  assert.deepEqual(result.result, {
    ok: false,
    error: "OCI call limit exceeded (100)"
  });
});

for (const cancellation of [false, true]) {
  test(`sandbox aborts and drains OCI work on ${cancellation ? "cancellation" : "deadline"}`, { timeout: 5000 }, async () => {
    const controller = new AbortController();
    let signal: AbortSignal | undefined;
    let rpcSettled = false;
    let terminateCalls = 0;
    let hostCalls = 0;
    const request: HostRpcRequest = {
      binding: "oracle",
      namespace: "oci",
      operation: "config",
      payload: {}
    };
    const provider = testProvider((_code, options) => {
      signal = options.signal;
      void options.hostRpc(request);
      return {
        result: new Promise(() => undefined),
        async terminate() {
          terminateCalls += 1;
          // Teardown must not admit new OCI work after aborting the accepted call.
          await options.hostRpc(request);
        }
      };
    });

    const startedAt = Date.now();
    const result = await runJavaScript("while (true) {}", {
      timeoutSeconds: cancellation ? 30 : 1,
      signal: controller.signal,
      hostRpc: async (_request, rpcSignal) => new Promise<null>(resolve => {
        hostCalls += 1;
        rpcSignal?.addEventListener("abort", () => {
          setTimeout(() => {
            rpcSettled = true;
            resolve(null);
          }, 25);
        }, { once: true });
        if (cancellation) controller.abort();
      }),
      isolationProvider: provider
    });

    assert.equal(result.timedOut, !cancellation);
    assert.equal(result.exitCode, cancellation ? 1 : -1);
    assert.equal(result.error?.message, cancellation ? "sandbox execution cancelled" : "sandbox run deadline exceeded");
    assert.equal(signal?.aborted, true);
    assert.equal(rpcSettled, true);
    assert.equal(terminateCalls, 1);
    assert.equal(hostCalls, 1);
    assert(Date.now() - startedAt < 5000);
  });
}

test("a pre-cancelled execution never starts the provider", async () => {
  const result = await runJavaScript("42", {
    signal: AbortSignal.abort(),
    hostRpc: async () => assert.fail("OCI must not start"),
    isolationProvider: testProvider(() => assert.fail("provider must not start"))
  });
  assert.equal(result.error?.message, "sandbox execution cancelled");
  assert.equal(result.timedOut, false);
});

test("sandbox reports isolation provider cleanup failures", async () => {
  const provider = testProvider(() => ({
    result: Promise.resolve({
      result: 42,
      error: null,
      stdout: "",
      stderr: "",
      exitCode: 0,
      timedOut: false
    }),
    async terminate() {
      throw new Error("cleanup broke");
    }
  }));

  const result = await runJavaScript("40 + 2;", {
    hostRpc: async () => null,
    isolationProvider: provider
  });

  assert.equal(result.result, null);
  assert.equal(result.exitCode, 1);
  assert.equal(result.error?.message, "isolation provider cleanup failed");
});

test("sandbox does not hide cleanup failures behind a timeout result", async () => {
  const provider = testProvider(() => ({
    result: Promise.resolve({
      result: null,
      error: { message: "sandbox run deadline exceeded" },
      stdout: "",
      stderr: "",
      exitCode: -1,
      timedOut: true
    }),
    async terminate() {
      throw new Error("cleanup broke after timeout");
    }
  }));

  const result = await runJavaScript("0;", {
    hostRpc: async () => null,
    isolationProvider: provider
  });

  assert.equal(result.timedOut, false);
  assert.equal(result.error?.message, "isolation provider cleanup failed");
});

test("sandbox preserves source and log strings across gRPC", async () => {
  const text = "\ud800|\udfff|😀|é|e\u0301|\0";
  const result = await runJavaScript(
    `const text = "${text}"; console.log(text); console.error(String.fromCharCode(0xdfff)); text;`,
    { timeoutSeconds: 10, hostRpc: async () => null }
  );
  assert.equal(result.exitCode, 0);
  assert.equal(result.error, null);
  assert.equal(result.result, text);
  assert.equal(result.stdout, text + "\n");
  assert.equal(result.stderr, "\udfff\n");
});

test("sandbox accepts source, combined logs, and result within their byte limits", async () => {
  const prefix = `console.log("x".repeat(${MAX_STDOUT_BYTES - 2}));
    console.error("x".repeat(${MAX_STDERR_BYTES - 2})); return "x".repeat(${1024 * 1024 - 2});\n`;
  const code = prefix + "\n".repeat(MAX_CODE_BYTES - Buffer.byteLength(prefix));
  const result = await runJavaScript(code, { timeoutSeconds: 10, hostRpc: async () => null });
  assert.equal(Buffer.byteLength(code), MAX_CODE_BYTES);
  assert.equal(result.exitCode, 0);
  assert.equal(Buffer.byteLength(JSON.stringify(result.result)), 1024 * 1024);
  assert.equal(Buffer.byteLength(result.stdout), MAX_STDOUT_BYTES - 1);
  assert.equal(Buffer.byteLength(result.stderr), MAX_STDERR_BYTES - 1);
});

test("caught output-limit errors remain structured script failures", async () => {
  const result = await runJavaScript(
    `try { console.log("x".repeat(${MAX_STDOUT_BYTES})); } catch {} 42;`,
    { hostRpc: async () => null }
  );
  assert.equal(result.exitCode, 1);
  assert.equal(result.error?.message, "Sandbox output exceeded limit");
  assert.equal(Buffer.byteLength(result.stdout), MAX_STDOUT_BYTES);
});

for (const [method, stream, limit] of [
  ["log", "stdout", MAX_STDOUT_BYTES],
  ["error", "stderr", MAX_STDERR_BYTES]
] as const) {
  for (const caught of [false, true]) {
    test(`multibyte ${stream} overflow survives gRPC (caught: ${caught})`, async () => {
      const log = `console.${method}("a".repeat(${limit - 1}) + "😀");`;
      const result = await runJavaScript(caught ? `try { ${log} } catch {} 42;` : log, {
        hostRpc: async () => null
      });
      assert.equal(result.exitCode, 1);
      assert.equal(result.timedOut, false);
      assert.equal(result.result, null);
      assert.equal(result.error?.message, `Sandbox ${caught ? "output" : stream} exceeded limit`);
      assert.equal(result[stream], "a".repeat(limit - 1));
    });
  }
}

for (const invalid of ["manifest", "missing deadline"] as const) {
  test(`worker rejects invalid host input: ${invalid}`, async t => {
    if (invalid === "missing deadline") {
      const session = RunnerClient.prototype.session;
      t.mock.method(RunnerClient.prototype, "session", function (this: RunnerClient, ...args: Parameters<RunnerClient["session"]>) {
        return session.call(this, args[0]);
      });
    }
    const result = await runJavaScript("42", {
      timeoutSeconds: 10,
      hostRpc: async () => null,
      reflectionManifest: invalid === "manifest" ? [] as unknown as OciReflectionManifest : undefined
    });
    assert.equal(result.exitCode, 1);
    assert.equal(result.error?.message, "sandbox protocol failed");
  });
}

test("sandbox runs JavaScript and calls host OCI RPC", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const compute = new oci.core.ComputeClient();
    const response = await compute.listInstances({ compartmentId: "ocid1.compartment" });
    console.error("guest diagnostic");
    console.log(response.items[0].displayName);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return { items: [{ displayName: "bulletproof-tiger" }] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "guest diagnostic\n");
  assert.equal(result.stdout.trim(), "bulletproof-tiger");
  assert.deepEqual(requests, [
    {
      binding: "oracle",
      namespace: "oci",
      operation: "invoke",
      payload: {
        service: "core",
        client: { name: "ComputeClient" },
        operation: "listInstances",
        request: { compartmentId: "ocid1.compartment" }
      }
    }
  ]);
});

test("sandbox reports uncaught JavaScript errors without internal frames", async () => {
  const result = await runJavaScript(
    "missingTenantId;",
    {
      timeoutSeconds: 10,
      hostRpc: async () => ({})
    }
  );

  assert.equal(result.result, null);
  assert.deepEqual(result.error, {
    name: "ReferenceError",
    message: "missingTenantId is not defined"
  });
  assert.equal(result.exitCode, 1);
  assert.equal(result.stderr, "");
});

test("sandbox sends client initialization region in OCI RPC payloads", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const compute = new oci.core.ComputeClient({ region: "us-phoenix-1" });
    const DynamicComputeClient = oci.core.ComputeClient;
    const dynamic = new DynamicComputeClient({ region: "us-ashburn-1" });
    await compute.listInstances({ compartmentId: "ocid1.compartment" });
    await dynamic.getInstance({ instanceId: "ocid1.instance" });
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(requests.map(request => request.payload), [
    {
      service: "core",
      client: {
        name: "ComputeClient",
        options: { region: "us-phoenix-1" }
      },
      operation: "listInstances",
      request: { compartmentId: "ocid1.compartment" }
    },
    {
      service: "core",
      client: {
        name: "ComputeClient",
        options: { region: "us-ashburn-1" }
      },
      operation: "getInstance",
      request: { instanceId: "ocid1.instance" }
    }
  ]);
});

test("sandbox rejects unsupported client initialization options before host RPC", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    try {
      new oci.core.ComputeClient({ endpoint: "https://example.invalid" });
    } catch (error) {
      console.log(error.message);
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.match(result.stdout, /Unsupported OCI client option 'endpoint'/);
  assert.match(result.stdout, /Client options only support region/);
  assert.equal(hostCalls, 0);
});

test("sandbox rejects malformed client regions before host RPC", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    try {
      new oci.core.ComputeClient({ region: "example.com" });
    } catch (error) {
      console.log(error.message);
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.match(result.stdout, /Invalid OCI client option region 'example.com'/);
  assert.equal(hostCalls, 0);
});

test("sandbox does not expose Node process or inherited environment", async () => {
  process.env.OCI_JAVASCRIPT_SANDBOX_TEST_SECRET = "secret";
  const result = await runJavaScript(
    `console.log(typeof process);`,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  delete process.env.OCI_JAVASCRIPT_SANDBOX_TEST_SECRET;
  assert.equal(result.exitCode, 0);
  assert.equal(result.stdout.trim(), "undefined");
});

test("sandbox returns an explicit return value as structured result", async () => {
  const result = await runJavaScript(
    `
    const value = 41;
    return value + 1;
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.stdout, "");
  assert.equal(result.result, 42);
});

test("sandbox returns a trailing expression as structured result", async () => {
  const result = await runJavaScript(
    `
    const value = 41;
    value + 1;
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.result, 42);
});

test("sandbox rejects oversized structured results before host RPC", async () => {
  const result = await runJavaScript(
    `"x".repeat(1024 * 1024);`,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  assert.equal(result.result, null);
  assert.match(result.error?.message ?? "", /exceeding result limit 1048576 bytes/);
  assert.equal(result.exitCode, 1);
  assert.equal(result.timedOut, false);
});

test("sandbox infers a trailing expression when helper functions use return", async () => {
  const result = await runJavaScript(
    `
    function value() {
      return 41;
    }
    value() + 1;
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.result, 42);
});

test("sandbox bounds final expression inference inside isolate", async () => {
  const start = Date.now();
  const result = await runJavaScript(
    "let value;\n".repeat(50_000),
    {
      timeoutSeconds: 1,
      hostRpc: async () => null
    }
  );

  assert.equal(result.timedOut, true);
  assert(Date.now() - start < 5000);
});

test("sandbox returns explicit OCI results without stdout parsing", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const response = await oci.core.ComputeClient.listInstances({
      compartmentId: "ocid1.compartment",
      limit: 5
    });
    return response.items.map(instance => instance.displayName);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return { items: [{ displayName: "zavala" }] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.stdout, "");
  assert.deepEqual(result.result, ["zavala"]);
  assert.equal(requests.length, 1);
});

test("sandbox returns trailing OCI expressions without stdout parsing", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const response = await oci.core.ComputeClient.listInstances({
      compartmentId: "ocid1.compartment",
      limit: 5
    });
    response.items.map(instance => instance.displayName);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return { items: [{ displayName: "zavala" }] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.stdout, "");
  assert.deepEqual(result.result, ["zavala"]);
  assert.equal(requests.length, 1);
});

test("sandbox follows OCI list page tokens through normal RPC calls", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const compute = new oci.core.ComputeClient();
    const first = await compute.listInstances({
      compartmentId: "ocid1.compartment",
      limit: 2
    });
    const second = await compute.listInstances({
      compartmentId: "ocid1.compartment",
      limit: 2,
      page: first.opcNextPage
    });
    [...first.items, ...second.items].map(item => item.id);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        if (requests.length === 1) {
          return { items: [{ id: "a" }], opcNextPage: "next" };
        }
        return { items: [{ id: "b" }], opcNextPage: null };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.result, ["a", "b"]);
  assert.deepEqual(requests.map(request => request.payload), [
    {
      service: "core",
      client: { name: "ComputeClient" },
      operation: "listInstances",
      request: {
        compartmentId: "ocid1.compartment",
        limit: 2
      }
    },
    {
      service: "core",
      client: { name: "ComputeClient" },
      operation: "listInstances",
      request: {
        compartmentId: "ocid1.compartment",
        limit: 2,
        page: "next"
      }
    }
  ]);
});

test("sandbox exposes only allowlisted host RPC error details", async () => {
  const result = await runJavaScript(
    `
    try {
      await oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" });
    } catch (error) {
      return {
        message: error.message,
        name: error.name,
        statusCode: error.statusCode,
        serviceCode: error.serviceCode,
        opcRequestId: error.opcRequestId,
        keys: Object.keys(error).sort(),
        serialized: JSON.stringify(error)
      };
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        const error = new Error("bad request");
        Object.defineProperties(error, {
          statusCode: { value: 400 },
          serviceCode: { value: "InvalidParameter" },
          opcRequestId: { value: "req1" },
          requestEndpoint: { value: "https://internal.example/signed?token=secret" },
          response: {
            value: {
              headers: { authorization: "secret authorization" },
              body: { message: "secret response body" }
            }
          },
          cause: { value: new Error("secret cause") }
        });
        throw error;
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.result, {
    message: "OCI call failed",
    name: "Error",
    statusCode: 400,
    serviceCode: "InvalidParameter",
    opcRequestId: "req1",
    keys: ["opcRequestId", "serviceCode", "statusCode"],
    serialized: "{\"statusCode\":400,\"serviceCode\":\"InvalidParameter\",\"opcRequestId\":\"req1\"}"
  });
});

test("sandbox preserves uncaught OCI error metadata", async t => {
  for (const [statusCode, serviceCode] of [[400, "InvalidParameter"], [429, "TooManyRequests"], [503, "ServiceUnavailable"]] as const) {
    await t.test(String(statusCode), async () => {
      const details = { statusCode, serviceCode, opcRequestId: "example-request",
        targetService: "Identity", operationName: "listCompartments" };
      const result = await runJavaScript("await oci.identity.IdentityClient.listCompartments({})", {
        timeoutSeconds: 10,
        hostRpc: async () => {
          throw Object.assign(new Error("private SDK message"), details, {
            response: { body: "private response" }, cause: new Error("private cause")
          });
        }
      });
      assert.deepEqual(result, {
        result: null, error: { message: "OCI call failed", name: "Error", ...details },
        stdout: "", stderr: "", exitCode: 1, timedOut: false
      });
    });
  }
});

test("sandbox does not attach a caught OCI failure to a later JavaScript error", async () => {
  const result = await runJavaScript(`
    try { await oci.config(); } catch (_) {}
    throw new Error("later failure");
  `, {
    timeoutSeconds: 10,
    hostRpc: async () => { throw Object.assign(new Error("service failure"), { statusCode: 503 }); }
  });
  assert.deepEqual(result.error, { message: "later failure", name: "Error" });
});

test("sandbox returns multiline explicit results", async () => {
  const result = await runJavaScript(
    `
    const response = await oci.identity.IdentityClient.listRegions({ limit: 100 });
    return response.items.map(region => ({
      key: region.key,
      name: region.name
    }));
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => ({
        items: [
          { key: "IAD", name: "us-ashburn-1" },
          { key: "SJC", name: "us-sanjose-1" }
        ]
      })
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.stdout, "");
  assert.deepEqual(result.result, [
    { key: "IAD", name: "us-ashburn-1" },
    { key: "SJC", name: "us-sanjose-1" }
  ]);
});

test("sandbox reflects OCI services clients and operations from manifest", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    return {
      services: Object.keys(oci),
      hasCore: "core" in oci,
      hasUnknownService: "notAService" in oci,
      unknownServiceType: typeof oci.notAService,
      coreClients: Object.keys(oci.core),
      computeFactoryKeys: Object.keys(oci.core.ComputeClient),
      computeClientKeys: Object.keys(oci.core.ComputeClient()),
      computeOwnKeys: Reflect.ownKeys(oci.core.ComputeClient()).filter(key => typeof key === "string"),
      hasListInstances: "listInstances" in oci.core.ComputeClient()
    };
    `,
    {
      timeoutSeconds: 10,
      reflectionManifest: {
        services: {
          core: {
            clients: {
              ComputeClient: {
                operations: ["getInstance", "listInstances"]
              },
              VirtualNetworkClient: {
                operations: ["getVcn"]
              }
            }
          },
          identity: {
            clients: {
              IdentityClient: {
                operations: ["listRegions"]
              }
            }
          }
        }
      },
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.result, {
    services: ["config", "core", "identity"],
    hasCore: true,
    hasUnknownService: false,
    unknownServiceType: "undefined",
    coreClients: ["ComputeClient", "VirtualNetworkClient"],
    computeFactoryKeys: ["getInstance", "listInstances"],
    computeClientKeys: ["getInstance", "listInstances"],
    computeOwnKeys: ["getInstance", "listInstances"],
    hasListInstances: true
  });
  assert.equal(hostCalls, 0);
});

test("sandbox does not expose custom OCI client helper", async () => {
  const result = await runJavaScript(
    `
    return {
      clientType: typeof oci.client,
      hasClient: "client" in oci
    };
    `,
    {
      timeoutSeconds: 10,
      reflectionManifest: {
        services: {
          core: {
            clients: {
              ComputeClient: {
                operations: ["listInstances"]
              }
            }
          }
        }
      },
      hostRpc: async () => ({})
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.result, {
    clientType: "undefined",
    hasClient: false
  });
});

test("sandbox OCI proxies are not mistaken for promises", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const binding = await oci;
    const service = await oci.core;
    const factory = await oci.core.ComputeClient;
    const client = await new oci.core.ComputeClient();
    return {
      bindingKeys: Object.keys(binding),
      serviceKeys: Object.keys(service),
      factoryKeys: Object.keys(factory),
      clientKeys: Object.keys(client),
      clientThenType: typeof client.then,
      clientJsonType: typeof client.toJSON
    };
    `,
    {
      timeoutSeconds: 10,
      reflectionManifest: {
        services: {
          core: {
            clients: {
              ComputeClient: {
                operations: ["listInstances"]
              }
            }
          }
        }
      },
      hostRpc: async request => {
        requests.push(request);
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(requests.length, 0);
  assert.deepEqual(result.result, {
    bindingKeys: ["config", "core"],
    serviceKeys: ["ComputeClient"],
    factoryKeys: ["listInstances"],
    clientKeys: ["listInstances"],
    clientThenType: "undefined",
    clientJsonType: "undefined"
  });
});

test("sandbox does not extend execution for RPC calls triggered during result serialization", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    const value = {
      get name() {
        oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" });
        return "zavala";
      }
    };
    return value;
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return { items: [] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.deepEqual(result.result, { name: "zavala" });
  assert.equal(hostCalls, 0);
});

test("sandbox blocks Node built-ins and network access", async () => {
  const result = await runJavaScript(
    `
    console.log(typeof process);
    console.log(typeof require);
    console.log(typeof fetch);
    console.log(typeof WebSocket);
    try {
      await import("node:fs");
      console.log("fs imported");
    } catch (error) {
      console.log("fs blocked");
    }
    try {
      await import("node:net");
      console.log("net imported");
    } catch (error) {
      console.log("net blocked");
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => null
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.stdout.trim().split("\n"), [
    "undefined",
    "undefined",
    "undefined",
    "undefined",
    "fs blocked",
    "net blocked"
  ]);
});

test("sandbox does not expose host RPC bridge internals", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    console.log(typeof __hostRpc);
    console.log(typeof __ociSandboxDone);
    try {
      oci = {};
    } catch (error) {
      console.log("oci hardened");
    }
    console.log(typeof oci.core.ComputeClient.listInstances);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.stdout.trim().split("\n"), [
    "undefined",
    "undefined",
    "oci hardened",
    "function"
  ]);
  assert.equal(hostCalls, 0);
});

test("sandbox rejects fire-and-forget host RPC calls after draining them", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" });
    console.log("user code returned");
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        await new Promise(resolve => setTimeout(resolve, 50));
        hostCalls += 1;
        return { items: [] };
      }
    }
  );

  assert.equal(result.exitCode, 1);
  assert.equal(result.error?.message, "JavaScript completed with unawaited OCI calls");
  assert.equal(result.stderr, "");
  assert.equal(result.stdout, "");
  assert.equal(hostCalls, 1);
});

test("sandbox rejects provider completion while accepted OCI work is pending", async () => {
  let rpcSettled = false;
  const provider = testProvider((_code, options) => {
    queueMicrotask(() => {
      void options.hostRpc({
        binding: "oracle",
        namespace: "oci",
        operation: "config",
        payload: {}
      });
    });
    return {
      result: Promise.resolve({
        result: "completed",
        error: null,
        stdout: "",
        stderr: "",
        exitCode: 0,
        timedOut: false
      }),
      async terminate() {}
    };
  });

  const result = await runJavaScript("0;", {
    timeoutSeconds: 10,
    hostRpc: async () => {
      await new Promise(resolve => setTimeout(resolve, 25));
      rpcSettled = true;
      return {};
    },
    isolationProvider: provider
  });

  assert.equal(result.result, null);
  assert.equal(result.exitCode, 1);
  assert.equal(result.error?.message, "JavaScript completed with unawaited OCI calls");
  assert.equal(rpcSettled, true);
});

test("sandbox bounds cleanup when accepted OCI work ignores cancellation", { timeout: 10_000 }, async () => {
  const provider = testProvider((_code, options) => {
    queueMicrotask(() => void options.hostRpc({
      binding: "oracle",
      namespace: "oci",
      operation: "config",
      payload: {}
    }));
    return {
      result: Promise.resolve({
        result: "completed",
        error: null,
        stdout: "",
        stderr: "",
        exitCode: 0,
        timedOut: false
      }),
      async terminate() {}
    };
  });
  const result = await runJavaScript("0;", {
    hostRpc: async () => new Promise(() => {}),
    isolationProvider: provider
  });
  assert.equal(result.error?.message, "OCI cleanup did not complete");
  assert.equal(result.exitCode, 1);
});

test("sandbox supports explicitly awaited host RPC chains", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    await oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" })
      .then(() => oci.core.ComputeClient.getInstance({ instanceId: "ocid1.instance" }));
    console.log("user code returned");
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.equal(result.stdout.trim(), "user code returned");
  assert.equal(hostCalls, 2);
});

test("sandbox caps concurrent host OCI RPC calls", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    const calls = Array.from({ length: 8 }, () =>
      oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" })
    );
    const results = await Promise.allSettled(calls);
    const rejected = results.find(result => result.status === "rejected");
    console.log(rejected.reason.message);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        await new Promise(resolve => setTimeout(resolve, 100));
        return { items: [] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.match(result.stdout, /too many concurrent OCI calls/);
  assert.equal(hostCalls, 4);
});

test("sandbox rejects oversized direct host RPC requests", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    try {
      await oci.core.ComputeClient.listInstances({ value: "x".repeat(1024 * 1024) });
    } catch (error) {
      console.log(error.message);
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return {};
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.match(result.stdout, /OCI request exceeded/);
  assert.equal(hostCalls, 0);
});

test("sandbox serializes non-JSON request values and deserializes host results", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const response = await oci.core.ComputeClient.listInstances({
      when: new Date("2026-06-03T00:00:00.000Z"),
      page: undefined,
      big: 123n,
      bytes: new Uint8Array([1, 2, 3]),
      tags: new Map([["a", 1]])
    });
    console.log(response.when instanceof Date);
    console.log(response.big === 123n);
    console.log(response.bytes[2]);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return {
          when: { __oci_wire_type: "datetime", value: "2026-06-03T00:00:00.000Z" },
          big: { __oci_wire_type: "bigint", value: "123" },
          bytes: { __oci_wire_type: "bytes", encoding: "base64", value: "AQID" }
        };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.stdout.trim().split("\n"), ["true", "true", "3"]);
  assert.deepEqual(requests[0].payload.request, {
    when: { __oci_wire_type: "datetime", value: "2026-06-03T00:00:00.000Z" },
    big: { __oci_wire_type: "bigint", value: "123" },
    bytes: { __oci_wire_type: "bytes", encoding: "base64", value: "AQID" },
    tags: { __oci_wire_type: "map", items: [["a", 1]] }
  });
});

test("sandbox uses captured native Base64 methods and rejects malformed bytes", async () => {
  const vectors = [0, 1, 2, 3, 255].map(length =>
    Array.from({ length }, (_, index) => (index * 71 + length) % 256));
  const encoded: unknown[] = [];
  const result = await runJavaScript(`
    const vectors = ${JSON.stringify(vectors)};
    Uint8Array.prototype.toBase64 = Uint8Array.fromBase64 = Reflect.apply = () => {
      throw new Error("mutated Base64");
    };
    const roundtrips = [];
    for (const vector of vectors) {
      const response = await oci.core.ComputeClient.listInstances({ bytes: new Uint8Array(vector) });
      roundtrips.push(Array.from(response.bytes));
    }
    let malformedRejected = false;
    try {
      await oci.core.ComputeClient.listInstances({ malformed: true });
    } catch (error) {
      malformedRejected = error instanceof SyntaxError;
    }
    return { roundtrips, malformedRejected };
  `, {
    timeoutSeconds: 10,
    hostRpc: async request => {
      const payload = request.payload.request as Record<string, any>;
      if (payload.malformed) {
        return { bytes: { __oci_wire_type: "bytes", value: "AQ!ID" } };
      }
      encoded.push(payload.bytes);
      return { bytes: payload.bytes };
    }
  });
  assert.equal(result.exitCode, 0);
  assert.deepEqual(result.result, { roundtrips: vectors, malformedRejected: true });
  assert.deepEqual(encoded, vectors.map(vector => ({
    __oci_wire_type: "bytes", encoding: "base64", value: Buffer.from(vector).toString("base64")
  })));
});

test("sandbox OCI bridge does not depend on user-mutated globals", async () => {
  const result = await runJavaScript(
    `
    globalThis.String = () => { throw "polluted String"; };
    globalThis.Date = null;
    globalThis.Uint8Array = null;
    globalThis.BigInt = null;
    globalThis.Map = null;
    globalThis.Set = null;
    globalThis.Error = null;
    globalThis.Proxy = null;
    globalThis.Promise = null;

    const response = await oci.core.ComputeClient.listInstances({
      compartmentId: "ocid1.compartment"
    });
    return {
      when: response.when.toISOString(),
      big: response.big === 123n,
      byte: response.bytes[2],
      tag: response.tags.get("a"),
      hasCompute: Object.keys(oci.core).includes("ComputeClient")
    };
    `,
    {
      timeoutSeconds: 10,
      reflectionManifest: {
        services: {
          core: {
            clients: {
              ComputeClient: {
                operations: ["listInstances"]
              }
            }
          }
        }
      },
      hostRpc: async () => ({
        when: { __oci_wire_type: "datetime", value: "2026-06-03T00:00:00.000Z" },
        big: { __oci_wire_type: "bigint", value: "123" },
        bytes: { __oci_wire_type: "bytes", encoding: "base64", value: "AQID" },
        tags: { __oci_wire_type: "map", items: [["a", 1]] }
      })
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.deepEqual(result.result, {
    when: "2026-06-03T00:00:00.000Z",
    big: true,
    byte: 3,
    tag: 1,
    hasCompute: true
  });
});

test("sandbox rejects unknown tagged host result values", async () => {
  const result = await runJavaScript(
    `
    try {
      await oci.core.ComputeClient.getInstance({ instanceId: "ocid1.instance" });
    } catch (error) {
      console.log(error.message);
    }
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => ({
        value: { __oci_wire_type: "mystery", value: "x" }
      })
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.match(result.stdout, /Unknown OCI wire type 'mystery'/);
});

test("sandbox caps request serialization depth", async () => {
  const requests: HostRpcRequest[] = [];
  const result = await runJavaScript(
    `
    const root = {};
    let cursor = root;
    for (let index = 0; index < 100; index += 1) {
      cursor.next = {};
      cursor = cursor.next;
    }
    await oci.core.ComputeClient.listInstances(root);
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async request => {
        requests.push(request);
        return { items: [] };
      }
    }
  );

  assert.equal(result.exitCode, 0);
  assert.equal(result.stderr, "");
  assert.match(JSON.stringify(requests[0].payload.request), /\[MaxDepth]/);
});

test("sandbox rejects non-finite timeout values", async () => {
  let providerCalls = 0;
  const provider = testProvider(() => {
    providerCalls += 1;
    throw new Error("provider must not run");
  });
  await assert.rejects(
    runJavaScript("console.log('nope');", {
      timeoutSeconds: Number.NaN,
      hostRpc: async () => null,
      isolationProvider: provider
    }),
    /timeout must be a finite number/
  );
  assert.equal(providerCalls, 0);
});

test("sandbox rejects oversized source before spawning a worker", async () => {
  await assert.rejects(
    runJavaScript("x".repeat(1024 * 1024 + 1), {
      hostRpc: async () => null
    }),
    /JavaScript code exceeds 1048576 bytes/
  );
});

test("sandbox caps the total number of OCI calls", async () => {
  let hostCalls = 0;
  const result = await runJavaScript(
    `
    let message = "";
    for (let index = 0; index < 101; index += 1) {
      try {
        await oci.core.ComputeClient.listInstances({ compartmentId: "ocid1.compartment" });
      } catch (error) {
        message = error.message;
      }
    }
    message;
    `,
    {
      timeoutSeconds: 10,
      hostRpc: async () => {
        hostCalls += 1;
        return { items: [] };
      }
    }
  );

  assert.equal(hostCalls, 100);
  assert.match(String(result.result), /OCI call limit exceeded \(100\)/);
});
