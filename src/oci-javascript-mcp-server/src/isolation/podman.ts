/*
 * Copyright (c) 2026, Oracle and/or its affiliates.
 * Licensed under the Universal Permissive License v1.0 as shown at
 * https://oss.oracle.com/licenses/upl.
 */

import { spawn, type ChildProcess } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createServer } from "node:net";
import { credentials } from "@grpc/grpc-js";
import { generate } from "selfsigned";
import { IsolationProviderRequirementError, MAX_RESULT_BYTES, positiveIntegerEnv, withDeadline } from "../sandbox-common.ts";
import type { IsolationExecution, IsolationProvider } from "../types.ts";
import { startGrpcExecution } from "./grpc-execution.ts";

const DEFAULT_IMAGE = "localhost/oci-javascript-mcp-runner:dev";
const DEFAULT_MEMORY_LIMIT_MB = 128;
const RUNNER_PORT = 50051;
const PODMAN_COMMAND_TIMEOUT_MS = 5000;
// Reserve time below the sandbox's 6s outer guard to join killed children.
const PROVIDER_CLEANUP_TIMEOUT_MS = 5000;
const PODMAN_CLOSE_GRACE_MS = 1000;
const SAFE_IMAGE_REFERENCE = /^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,255}$/;

const VERSION_OUTPUT_LIMIT = 1024;
const PODMAN_VERSION = /^\S+ version (\d{1,9})\.(\d{1,9})\.(\d{1,9})(?!\d)([^\r\n]*)$/;

type VersionProbe = {
  controller: AbortController;
  waiters: number;
  result: Promise<void>;
};

export class PodmanIsolationProvider implements IsolationProvider {
  readonly #cliPath: string;
  readonly #image: string;
  #versionAccepted = false;
  #versionProbe?: VersionProbe;

  async #checkVersion(deadlineMs: number, signal: AbortSignal): Promise<void> {
    signal.throwIfAborted();
    const remainingMs = deadlineMs - Date.now();
    if (remainingMs <= 0) throw new Error("sandbox run deadline exceeded");
    if (this.#versionAccepted) return;
    if (!this.#versionProbe) {
      const controller = new AbortController();
      const probe: VersionProbe = {
        controller,
        waiters: 0,
        result: checkPodmanVersion(this.#cliPath, controller.signal).then(() => {
          if (!controller.signal.aborted) this.#versionAccepted = true;
        }).finally(() => {
          if (this.#versionProbe === probe) this.#versionProbe = undefined;
        })
      };
      this.#versionProbe = probe;
    }
    const probe = this.#versionProbe;
    probe.waiters += 1;
    try {
      await withDeadline(probe.result, remainingMs, signal);
    } finally {
      probe.waiters -= 1;
      if (probe.waiters === 0 && this.#versionProbe === probe) {
        // A caller ending its run may only stop the probe if nobody else needs it.
        this.#versionProbe = undefined;
        probe.controller.abort();
        await probe.result.catch(() => {});
      }
    }
  }

  constructor(options: { cliPath?: string; image?: string } = {}) {
    this.#cliPath = options.cliPath ?? "podman";
    if (!this.#cliPath || this.#cliPath.includes("\0")) {
      throw new Error("Podman CLI path is invalid");
    }
    this.#image = validateImage(options.image ?? DEFAULT_IMAGE);
  }

  run(
    code: string,
    options: Parameters<IsolationProvider["run"]>[1]
  ): IsolationExecution {
    const id = randomUUID();
    const name = `oci-javascript-${id}`;
    const network = `oci-javascript-${id}`;
    const versionCancellation = new AbortController();
    const versionSignal = AbortSignal.any([options.signal, versionCancellation.signal]);
    let networkStarted = false;
    let active: IsolationExecution | undefined;
    let child: ChildProcess | undefined;
    let close = Promise.resolve();
    let closed = true;
    let completed = false;
    let responseStarted = false;
    let stopping = false;
    let startupError: unknown;
    const ready = (async () => {
      await this.#checkVersion(options.deadlineMs, versionSignal);
      versionSignal.throwIfAborted();
      const tls = createTlsBootstrap();
      if (Date.now() >= options.deadlineMs) throw new Error("sandbox run deadline exceeded");
      networkStarted = true;
      await runPodman(this.#cliPath, [
        "network", "create", "--internal", "--disable-dns", network
      ]);
      if (stopping) {
        throw new Error("sandbox execution cancelled");
      }
      const port = await availablePort();
      child = spawn(this.#cliPath, [
        "run",
        "--rm",
        "--interactive",
        "--pull", "never",
        "--log-driver", "none",
        "--name", name,
        "--cpus", "1",
        "--memory", "512m",
        "--pids-limit", "64",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--network", network,
        "--publish", `127.0.0.1:${port}:${RUNNER_PORT}`,
        "--user", "65532:65532",
        "--ulimit", "nofile=64:64",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
        this.#image
      ], {
        env: runnerEnvironment(),
        stdio: ["pipe", "ignore", "ignore"],
        detached: process.platform !== "win32"
      });
      closed = false;
      const failed = new Promise<Error>(resolveFailure => {
        child!.once("error", () => {
          if (!responseStarted) resolveFailure(new Error("sandbox runner failed"));
        });
        close = new Promise<void>(resolveClose => child!.once("close", () => {
          closed = true;
          resolveClose();
          if (!responseStarted) {
            resolveFailure(new Error("sandbox runner exited before completing its session"));
          }
        }));
      });
      if (!child.stdin) {
        throw new Error("sandbox runner input is unavailable");
      }
      child.stdin.on("error", () => {});
      child.stdin.end(`${JSON.stringify(tls.runner)}\n`);
      const session = startGrpcExecution(
        `127.0.0.1:${port}`,
        tls.credentials,
        code,
        {
          ...options,
          memoryLimitMb: positiveIntegerEnv(
            "OCI_JAVASCRIPT_ISOLATE_MEMORY_MB",
            DEFAULT_MEMORY_LIMIT_MB
          ),
          maxResultBytes: MAX_RESULT_BYTES
        },
        () => { responseStarted = true; }
      );
      active = {
        result: Promise.race([session.result, failed.then(error => { throw error; })]),
        terminate: session.terminate
      };
      return active;
    })().catch(error => {
      startupError = error;
      return undefined;
    });
    const result = ready.then(execution => {
      if (!execution) {
        throw startupError;
      }
      return execution.result.then(value => {
        completed = true;
        return value;
      });
    });
    let cleanup: Promise<void> | undefined;
    const terminate = () => cleanup ??= (async () => {
      stopping = true;
      versionCancellation.abort();
      const cleanupDeadlineMs = performance.now() + PROVIDER_CLEANUP_TIMEOUT_MS;
      await ready;
      if (!networkStarted) return;
      if (startupError instanceof PodmanCloseTimeout) {
        // Removing the network before its creator closes could miss a later creation.
        await withDeadline(startupError.closed, cleanupDeadlineMs - performance.now());
      }
      await active?.terminate();
      if (child) {
        if (completed && !closed) {
          await waitForClose(close, Math.min(500, Math.max(0, cleanupDeadlineMs - performance.now())));
        }
        if (!closed) killChildTree(child);
      }
      const errors: unknown[] = [];
      if (child) {
        await runPodman(this.#cliPath, ["rm", "--force", "--ignore", name], cleanupDeadlineMs)
          .catch(error => errors.push(error));
        if (!closed) await waitForClose(close, 500);
        if (!closed) errors.push(new Error("sandbox runner did not close"));
      }
      await runPodman(this.#cliPath, ["network", "rm", "--ignore", network], cleanupDeadlineMs)
        .catch(error => errors.push(error));
      if (errors.length > 0) {
        throw errors[0];
      }
    })();
    return { result, terminate };
  }
}

async function checkPodmanVersion(command: string, signal: AbortSignal): Promise<void> {
  const output = await new Promise<string>((resolve, reject) => {
    const child = spawn(command, ["--version"], {
      env: runnerEnvironment(),
      stdio: ["ignore", "pipe", "ignore"],
      detached: process.platform !== "win32"
    });
    const deadlineMs = performance.now() + PODMAN_COMMAND_TIMEOUT_MS;
    let output = "";
    let stopped: Error | undefined;
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      if (error) reject(error);
      else resolve(output);
    };
    const stop = (error: Error) => {
      if (settled || stopped) return;
      stopped = error;
      clearTimeout(timer);
      timer = setTimeout(() => {
        child.stdout?.destroy();
        child.unref();
        finish(error);
      }, PODMAN_CLOSE_GRACE_MS);
      // A failed spawn can leave a handle with no process until error and close arrive.
      if (!child.pid) return;
      try {
        killChildTree(child);
      } catch {
        // A signalling failure does not establish that the CLI has closed.
      }
    };
    const abort = () => stop(new Error("Podman version check cancelled"));
    let timer = setTimeout(() => stop(new Error("Podman version check timed out")), PODMAN_COMMAND_TIMEOUT_MS);
    signal.addEventListener("abort", abort, { once: true });
    child.stdout?.on("data", (chunk: Buffer) => {
      if (settled || stopped) return;
      if (output.length + chunk.length > VERSION_OUTPUT_LIMIT) {
        stop(new Error("Podman version output exceeds the limit"));
        return;
      }
      output += chunk.toString("latin1");
    });
    child.stdout?.on("error", () => stop(new Error("Podman version output could not be read")));
    child.on("error", () => {
      if (!stopped) stop(new Error("Podman version command failed"));
    });
    child.once("close", code => {
      if (stopped) finish(stopped);
      else if (performance.now() > deadlineMs) finish(new Error("Podman version check timed out"));
      else finish(code === 0 ? undefined : new Error("Podman version command exited unsuccessfully"));
    });
    if (signal.aborted) abort();
  });
  const version = PODMAN_VERSION.exec(output.trim());
  if (!version) throw new Error("Podman version is invalid");
  const major = Number(version[1]);
  const minor = Number(version[2]);
  const patch = Number(version[3]);
  const minimumPrerelease = major === 6 && minor === 1 && patch === 0
    && /^-(?:dev|rc)(?:$|[.+-]|\d)/.test(version[4]);
  if (major < 6 || (major === 6 && minor < 1) || minimumPrerelease) {
    throw new IsolationProviderRequirementError("Upgrade Podman to version 6.1.0 or newer to run JavaScript.");
  }
}

function killChildTree(child: ChildProcess): void {
  if (child.exitCode !== null || child.signalCode !== null) {
    return;
  }
  if (process.platform !== "win32" && child.pid) {
    try {
      process.kill(-child.pid, "SIGKILL");
      return;
    } catch {
      // Fall back to killing the direct child.
    }
  }
  child.kill("SIGKILL");
}

function waitForClose(close: Promise<void>, timeoutMs: number): Promise<void> {
  return new Promise(resolve => {
    const timeout = setTimeout(resolve, timeoutMs);
    timeout.unref();
    close.finally(() => {
      clearTimeout(timeout);
      resolve();
    });
  });
}

function createTlsBootstrap() {
  const certificate = (commonName: string) => generate(
    [{ name: "commonName", value: commonName }],
    {
      algorithm: "sha256",
      days: 1,
      keySize: 2048,
      extensions: [
        { name: "basicConstraints", cA: true },
        { name: "keyUsage", keyCertSign: true, digitalSignature: true, keyEncipherment: true },
        { name: "extKeyUsage", serverAuth: true, clientAuth: true },
        {
          name: "subjectAltName",
          altNames: [{ type: 2, value: commonName }]
        }
      ]
    }
  );
  const server = certificate("oci-javascript-runner");
  const client = certificate("oci-javascript-host");
  return {
    credentials: credentials.createSsl(
      Buffer.from(server.cert),
      Buffer.from(client.private),
      Buffer.from(client.cert)
    ),
    runner: {
      serverKey: server.private,
      serverCert: server.cert,
      clientCert: client.cert
    }
  };
}

class PodmanCloseTimeout extends Error {
  readonly closed: Promise<void>;

  constructor(child: ChildProcess) {
    super("Podman command timed out");
    this.closed = new Promise(resolve => child.once("close", () => resolve()));
  }
}

function runPodman(
  command: string,
  args: string[],
  deadlineMs = performance.now() + PODMAN_COMMAND_TIMEOUT_MS
): Promise<void> {
  const timeoutMs = Math.min(PODMAN_COMMAND_TIMEOUT_MS, deadlineMs - performance.now());
  if (timeoutMs <= 0) {
    return Promise.reject(new Error("Podman cleanup deadline exceeded"));
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    let timedOut = false;
    const child = spawn(command, args, {
      env: runnerEnvironment(),
      stdio: "ignore",
      detached: process.platform !== "win32"
    });
    const finish = (error?: Error) => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      error ? reject(error) : resolve();
    };
    child.on("error", () => {
      // A failed signal does not tell us the spawned CLI has closed.
      if (!timedOut) finish(new Error("Podman command failed"));
    });
    child.once("close", code => finish(
      timedOut || performance.now() > deadlineMs
        ? new Error("Podman command timed out")
        : code === 0
        ? undefined
        : new Error("Podman command exited unsuccessfully")
    ));
    let timeout = setTimeout(() => {
      timedOut = true;
      const joinMs = Math.max(0, deadlineMs + PODMAN_CLOSE_GRACE_MS - performance.now());
      timeout = setTimeout(() => finish(new PodmanCloseTimeout(child)), joinMs);
      timeout.unref();
      try {
        killChildTree(child);
      } catch {
        // Still wait for close or the end of the join budget if signalling throws.
      }
    }, timeoutMs);
    timeout.unref();
  });
}

function availablePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.unref();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      server.close(error => {
        if (error || !address || typeof address === "string") {
          reject(error ?? new Error("failed to allocate sandbox port"));
        } else {
          resolve(address.port);
        }
      });
    });
  });
}

function runnerEnvironment(): NodeJS.ProcessEnv {
  const environment: NodeJS.ProcessEnv = {};
  for (const name of ["PATH", "TMPDIR", "TMP", "TEMP", "NODE_V8_COVERAGE"]) {
    if (process.env[name]) {
      environment[name] = process.env[name];
    }
  }
  return environment;
}

function validateImage(value: string): string {
  if (!SAFE_IMAGE_REFERENCE.test(value)) {
    throw new Error("Podman image is invalid");
  }
  return value;
}
