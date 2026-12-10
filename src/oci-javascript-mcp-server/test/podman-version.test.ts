/*
 * Copyright (c) 2026, Oracle and/or its affiliates.
 * Licensed under the Universal Permissive License v1.0 as shown at
 * https://oss.oracle.com/licenses/upl.
 */

import assert from "node:assert/strict";
import childProcess from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { PassThrough } from "node:stream";
import test, { type TestContext } from "node:test";
import { setImmediate } from "node:timers/promises";
import { PodmanIsolationProvider } from "../src/isolation/podman.ts";
import { runJavaScript } from "../src/sandbox.ts";
import { executionToolResult } from "../src/tool-contracts.ts";

const upgrade = "Upgrade Podman to version 6.1.0 or newer to run JavaScript.";

type VersionProcess = childProcess.ChildProcess & { stdout: PassThrough };

function mockPodman(
  t: TestContext,
  version: (child: VersionProcess) => void,
  options: { started?: boolean; onKill?: (child: VersionProcess) => boolean } = {}
) {
  const commands: string[][] = [];
  const signals: Array<NodeJS.Signals | number | undefined> = [];
  const pid = 12345;
  let probe: VersionProcess | undefined;
  const signalChild = (signal?: NodeJS.Signals | number) => {
    signals.push(signal);
    return probe ? options.onKill?.(probe) ?? false : false;
  };
  if (options.started && process.platform !== "win32") {
    t.mock.method(process, "kill", (target: number, signal?: NodeJS.Signals | number) => {
      assert.equal(target, -pid);
      return signalChild(signal);
    });
  }
  t.mock.method(childProcess, "spawn", (_command: string, args: string[], spawnOptions: childProcess.SpawnOptions) => {
    const child = new childProcess.ChildProcess();
    t.mock.method(child, "kill", signalChild);
    commands.push(args);
    if (args[0] === "--version") {
      assert.deepEqual(spawnOptions.stdio, ["ignore", "pipe", "ignore"]);
      if (options.started) Object.defineProperty(child, "pid", { value: pid });
      probe = Object.assign(child, { stdout: new PassThrough() });
      version(probe);
    } else {
      // Fail creation deliberately so these tests never start a runner.
      queueMicrotask(() => child.emit("close", args[1] === "create" ? 1 : 0));
    }
    return child;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  const isolationProvider = new PodmanIsolationProvider();
  const run = (options: { signal?: AbortSignal; timeoutSeconds?: number } = {}) =>
    runJavaScript("42", { ...options, isolationProvider, hostRpc: async () => assert.fail("unexpected OCI call") });
  return { commands, run, signals };
}

function finishVersion(child: VersionProcess, output: string, code = 0): void {
  child.stdout.end(output);
  child.emit("close", code);
}

for (const version of ["5.7.0", "5.8.11", "6.0.9", "6.1.0-dev", "6.1.0-rc1", "6.1.0-rc", "6.1.0-rc.1"]) {
  test("Podman rejects " + version + " before creating sandbox resources", async t => {
    const { commands, run } = mockPodman(t, child =>
      queueMicrotask(() => finishVersion(child, "podman version " + version + "\n")));
    const response = executionToolResult(await run());
    assert.equal(response.isError, true);
    assert.deepEqual(response.structuredContent, {
      result: null, error: { message: upgrade }, stdout: "", stderr: "", exit_code: 1, timed_out: false
    });
    assert.deepEqual(commands, [["--version"]]);
  });
}

for (const [version, command = "podman"] of [
  ["6.1.0"], ["6.2.1"], ["6.10.0"], ["7.0.0"], ["6.1.0-2.fc44"], ["6.1.0+build.2"],
  ["6.1.0", "podman-remote-static-linux_amd64"], ["6.1.0", "podman6"],
  ["6.1.0", "podman-remote-static-darwin_arm64"], ["6.2.0-rc1"], ["6.3.0-dev"], ["6.1.0-rhel"],
  ["6.1.1-dev"]
]) {
  test("Podman accepts " + command + " version " + version + " before creating the network", async t => {
    const { commands, run } = mockPodman(t, child =>
      queueMicrotask(() => finishVersion(child, command + " version " + version + "\r\n")));
    await run();
    const name = commands[1]?.at(-1);
    assert.ok(name);
    assert.deepEqual(commands, [
      ["--version"], ["network", "create", "--internal", "--disable-dns", name],
      ["network", "rm", "--ignore", name]
    ]);
  });
}

for (const [label, output, code] of [
  ["empty output", "", 0],
  ["malformed output", "unexpected podman version 6.1.0 diagnostic", 0],
  ["incomplete version", "podman version 6.1", 0],
  ["multiple lines", "podman version 6.1.0\nunexpected diagnostic", 0],
  ["oversize output", "podman version 6.1.0+" + "x".repeat(8192), 0],
  ["nonzero exit", "podman version 6.1.0", 125]
] as const) {
  test("Podman rejects version command with " + label, async t => {
    const { commands, run, signals } = mockPodman(t, child =>
      queueMicrotask(() => finishVersion(child, output, code)), { started: label === "oversize output" });
    const result = await run();
    assert.equal(result.error?.message, "isolation provider failed");
    assert.equal(result.stderr, "");
    assert.deepEqual(commands, [["--version"]]);
    assert.deepEqual(signals, label === "oversize output" ? ["SIGKILL"] : []);
  });
}

test("Podman preserves a generic error when the version CLI cannot spawn", async t => {
  const { commands, run, signals } = mockPodman(t, child => queueMicrotask(() => {
    child.emit("error", new Error("private executable path"));
    child.emit("close", -1);
  }));
  assert.equal((await run()).error?.message, "isolation provider failed");
  assert.deepEqual(commands, [["--version"]]);
  assert.deepEqual(signals, []);
});

for (const timing of ["immediate", "microtask"] as const) {
  test("Podman cancels a version probe without signalling an unstarted process: " + timing, async t => {
    let child: VersionProcess | undefined;
    const { commands, run, signals } = mockPodman(t, probe => { child = probe; });
    const controller = new AbortController();
    let returned = false;
    const result = run({ signal: controller.signal }).then(value => {
      returned = true;
      return value;
    });
    assert.ok(child);
    assert.equal(child.pid, undefined);
    if (timing === "microtask") await Promise.resolve();
    controller.abort();
    await setImmediate();
    const returnedBeforeClose = returned;

    child.emit("error", new Error("fixture process did not start"));
    child.emit("close", -1);
    assert.equal((await result).error?.message, "sandbox execution cancelled");
    assert.equal(returnedBeforeClose, false);
    assert.deepEqual(commands, [["--version"]]);
    assert.deepEqual(signals, []);
  });
}

test("Podman rejects a version returned after the monotonic probe deadline", async t => {
  let now = 0;
  let delay = 5001;
  t.mock.method(performance, "now", () => now);
  const { commands, run } = mockPodman(t, child => queueMicrotask(() => {
    now += delay;
    finishVersion(child, "podman version 6.1.0");
  }));
  const response = executionToolResult(await run());
  assert.equal(response.isError, true);
  assert.deepEqual(response.structuredContent?.error, { message: "isolation provider failed" });
  assert.equal(response.structuredContent?.timed_out, false);
  assert.deepEqual(commands, [["--version"]]);
  delay = 0;
  await run();
  assert.deepEqual(commands.map(args => args[1] ?? args[0]), ["--version", "--version", "create", "rm"]);
});

test("Podman shares an in-flight version check, then starts another check on the next call", async t => {
  const { commands, run } = mockPodman(t, child =>
    queueMicrotask(() => finishVersion(child, "podman version 6.1.0")));
  await Promise.all([run(), run(), run(), run()]);
  assert.equal(commands.filter(args => args[0] === "--version").length, 1);
  assert.equal(commands.filter(args => args[1] === "create").length, 4);
  await run();
  assert.equal(commands.filter(args => args[0] === "--version").length, 2);
  assert.equal(commands.filter(args => args[1] === "create").length, 5);
});

test("Podman rejects a downgrade between calls to the same provider", async t => {
  let version = "6.1.0";
  const { commands, run } = mockPodman(t, child =>
    queueMicrotask(() => finishVersion(child, "podman version " + version)));
  await run();
  assert.deepEqual(commands.map(args => args[1] ?? args[0]), ["--version", "create", "rm"]);

  const previousCalls = commands.length;
  version = "5.7.0";
  const response = executionToolResult(await run());
  assert.equal(response.isError, true);
  assert.deepEqual(response.structuredContent?.error, { message: upgrade });
  assert.equal(response.structuredContent?.timed_out, false);
  assert.deepEqual(commands.slice(previousCalls), [["--version"]]);
});

test("Podman checks again after upgrading a rejected CLI", async t => {
  let version = "5.7.0";
  const { commands, run } = mockPodman(t, child =>
    queueMicrotask(() => finishVersion(child, "podman version " + version)));
  assert.equal((await run()).error?.message, upgrade);
  assert.deepEqual(commands, [["--version"]]);
  version = "6.1.0";
  await run();
  assert.deepEqual(commands.map(args => args[1] ?? args[0]), ["--version", "--version", "create", "rm"]);
});

test("Podman cancellation leaves the version check running for another caller", async t => {
  let probe: VersionProcess | undefined;
  const { commands, run } = mockPodman(t, child => { probe = child; });
  const controller = new AbortController();
  const cancelled = run({ signal: controller.signal });
  const continuing = run();
  controller.abort();
  assert.equal((await cancelled).error?.message, "sandbox execution cancelled");
  assert.deepEqual(commands, [["--version"]]);
  assert.ok(probe);
  finishVersion(probe, "podman version 6.1.0");
  await continuing;
  assert.deepEqual(commands.map(args => args[1] ?? args[0]), ["--version", "create", "rm"]);
});

for (const mode of ["deadline", "deadline during join", "probe timeout", "cancellation", "failed signal", "never closes"]) {
  test("Podman bounds version probe teardown on " + mode, async t => {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1000 });
    t.mock.method(performance, "now", () => Date.now());
    const controller = new AbortController();
    let closed = false;
    const { commands, run, signals } = mockPodman(t, () => {}, {
      started: true,
      onKill(child) {
        if (mode === "failed signal" || mode === "never closes") {
          child.emit("error", new Error("private signal error"));
          if (mode === "never closes") return false;
        }
        setTimeout(() => { closed = true; child.emit("close", null, "SIGKILL"); }, 50);
        return mode !== "failed signal";
      }
    });
    let completed = false;
    const expiresDuringJoin = mode === "deadline during join";
    const timeoutSeconds = mode === "deadline" ? 1 : expiresDuringJoin ? 5.025 : 30;
    const result = run({ signal: controller.signal, timeoutSeconds }).finally(() => { completed = true; });
    if (mode === "deadline") t.mock.timers.tick(1000);
    else if (mode === "probe timeout" || expiresDuringJoin) {
      t.mock.timers.tick(5000);
      if (expiresDuringJoin) t.mock.timers.tick(25);
    } else controller.abort();
    await setImmediate();
    assert.deepEqual(signals, ["SIGKILL"]);
    assert.equal(completed, false, "wait for close or the end of the join period");
    t.mock.timers.tick(mode === "never closes" ? 1000 : 50);
    const response = executionToolResult(await result);
    assert.equal(closed, mode !== "never closes");
    const callerExpired = mode === "deadline" || expiresDuringJoin;
    const message = callerExpired ? "sandbox run deadline exceeded"
      : mode === "probe timeout" ? "isolation provider failed" : "sandbox execution cancelled";
    assert.equal(response.isError, true);
    assert.deepEqual(response.structuredContent?.error, { message });
    assert.equal(response.structuredContent?.timed_out, callerExpired);
    assert.deepEqual(commands, [["--version"]]);
  });
}
