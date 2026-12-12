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
import type { SandboxResult } from "../src/types.ts";

function pendingNetwork(t: TestContext, spawnFails = false) {
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: 1000 });
  t.mock.method(performance, "now", () => Date.now());
  const create = new childProcess.ChildProcess();
  const state = { exists: false, closed: false };
  let name: string;
  const killCreate = t.mock.method(create, "kill", () => {
    create.emit("error", new Error("signal failed"));
    return false;
  });
  t.mock.method(childProcess, "spawn", (_command: string, args: string[]) => {
    if (args[0] === "--version") {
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
    if (args[0] === "network" && args[1] === "create") {
      name = args.at(-1)!;
      queueMicrotask(() => {
        if (spawnFails) {
          create.emit("error", new Error("spawn failed"));
          create.emit("close", -1);
        } else {
          create.emit("spawn");
        }
      });
      return create;
    }
    assert.deepEqual(args, ["network", "rm", "--ignore", name]);
    const remove = new childProcess.ChildProcess();
    t.mock.method(remove, "kill", () => false);
    queueMicrotask(() => {
      state.exists = false;
      remove.emit("close", 0);
    });
    return remove;
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });

  let reply: { result: SandboxResult; createClosed: boolean; networkExists: boolean } | undefined;
  const execution = runJavaScript("42", {
    timeoutSeconds: 3, hostRpc: async () => null, isolationProvider: new PodmanIsolationProvider()
  }).then(result => { reply = { result, createClosed: state.closed, networkExists: state.exists }; });
  return {
    state,
    killCreate,
    reply: () => reply,
    execution,
    async advance(ms: number) {
      t.mock.timers.tick(ms);
      await setImmediate();
    },
    closeCreate() {
      state.exists = true;
      state.closed = true;
      create.emit("close", 0);
    }
  };
}

for (const [label, closeDelay] of [["within", 300], ["after", 1400]] as const) {
  test(`Podman removes a network created ${label} the startup join period`, async t => {
    const network = pendingNetwork(t);
    await network.advance(0); // Complete the version check and start network creation.
    await network.advance(3000); // Script timeout starts teardown while create is still running.
    await network.advance(2000); // Startup command times out and its signal fails.
    assert.equal(network.killCreate.mock.callCount(), 1);
    if (closeDelay > 1000) await network.advance(1000); // Let the startup join expire.
    await network.advance(closeDelay > 1000 ? closeDelay - 1000 : closeDelay);
    network.closeCreate();
    await network.advance(0);

    const reply = network.reply();
    assert.ok(reply, "cleanup must finish once create closes and the network is removed");
    assert.equal(reply.result.timedOut, true);
    assert.equal(reply.createClosed, true, "create must close before reporting clean teardown");
    assert.equal(reply.networkExists, false);
    assert.equal(network.state.exists, false);
    await network.execution;
  });
}

test("Podman reports cleanup failure when network creation never closes", async t => {
  const network = pendingNetwork(t);
  await network.advance(0);
  await network.advance(3000);
  await network.advance(2000);
  await network.advance(1000);
  await network.advance(3000); // Six-second outer guard measured from the script timeout.
  assert.equal(network.killCreate.mock.callCount(), 1);
  assert.equal(network.reply()?.result.error?.message, "isolation provider cleanup failed");
});

test("Podman reports startup failure when network creation cannot spawn", async t => {
  const network = pendingNetwork(t, true);
  await network.advance(0);
  assert.equal(network.reply()?.result.error?.message, "isolation provider failed");
  assert.equal(network.killCreate.mock.callCount(), 0);
  assert.equal(network.state.exists, false);
});
