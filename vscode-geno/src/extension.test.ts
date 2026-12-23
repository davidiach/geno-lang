import * as assert from "node:assert";
import Module = require("node:module");

type Document = {
  uri: { scheme: string; fsPath: string; toString(): string };
  languageId: string;
  version: number;
  isClosed: boolean;
  isDirty: boolean;
  lineCount: number;
  lineAt(line: number): { text: string };
};
type Callback = (error: Error | null, stdout: string, stderr: string) => void;
class Position {
  constructor(public line: number, public character: number) {}
}
class Range {
  constructor(public start: Position, public end: Position) {}
}
class Diagnostic {
  constructor(public range: Range, public message: string, public severity: number) {}
}

const callbacks: Callback[] = [];
const diagnostics = new Map<string, Diagnostic[]>();
let save: (document: Document) => void;
let close: (document: Document) => void;
let change: (event: { document: Document }) => void;
const disposable = { dispose() {} };
let mockLsp: unknown;
let runFile: () => void;
const sentCommands: string[] = [];
const createdTerminals: unknown[] = [];
let disposedTerminals = 0;
const terminal = {
  name: "Geno", state: {} as Record<string, unknown>,
  show() {},
  dispose() { disposedTerminals++; },
  sendText(text: string) { sentCommands.push(text); },
};
const vscode = {
  window: {
    activeTextEditor: { document: document() },
    terminals: [terminal],
    createOutputChannel: () => ({ ...disposable, appendLine() {} }),
    createTerminal: (options: unknown) => { createdTerminals.push(options); return terminal; },
  },
  commands: { registerCommand: (_name: string, callback: () => void) => { runFile = callback; return disposable; } },
  workspace: {
    isTrusted: true,
    textDocuments: [],
    getConfiguration: () => ({ get: () => "geno" }),
    createFileSystemWatcher: () => disposable,
    onDidCreateFiles: () => disposable,
    onDidSaveTextDocument: (callback: typeof save) => { save = callback; return disposable; },
    onDidOpenTextDocument: () => disposable,
    onDidCloseTextDocument: (callback: typeof close) => { close = callback; return disposable; },
    onDidChangeTextDocument: (callback: typeof change) => { change = callback; return disposable; },
  },
  languages: {
    createDiagnosticCollection: () => ({
      ...disposable,
      set: (uri: Document["uri"], values: Diagnostic[]) => diagnostics.set(uri.toString(), values),
      delete: (uri: Document["uri"]) => diagnostics.delete(uri.toString()),
    }),
  },
  Position, Range, Diagnostic,
  DiagnosticSeverity: { Error: 0 },
};

// Exercise the compiled extension entrypoint with mocked VS Code/process edges.
const loader = Module as unknown as {
  _load(request: string, parent: unknown, isMain: boolean): unknown;
};
const originalLoad = loader._load;
loader._load = function(request, parent, isMain) {
  if (request === "vscode") return vscode;
  if (request === "child_process") {
    return { execFile: (_path: string, _args: string[], _opts: unknown, callback: Callback) => callbacks.push(callback) };
  }
  if (request === "vscode-languageclient/node") {
    if (mockLsp) return mockLsp;
    throw new Error("LSP unavailable");
  }
  return originalLoad.call(this, request, parent, isMain);
};

function document(scheme = "file"): Document {
  return {
    uri: { scheme, fsPath: "/tmp/main.geno", toString: () => `${scheme}:///tmp/main.geno` },
    languageId: "geno", version: 1, isClosed: false, isDirty: false, lineCount: 1,
    lineAt: (line) => { assert.strictEqual(line, 0); return { text: "abc" }; },
  };
}
function complete(error: Error | null, stderr = ""): void {
  callbacks.shift()!(error, "", stderr);
}

async function testLanguageClientFileFilters(): Promise<void> {
  const { matchGlobPattern } = require("vscode-languageclient/$test/common/utils/globPattern");
  const document = { fsPath: "/src/main.geno" };
  assert.strictEqual(matchGlobPattern("**/*.geno", document), true);
  assert.strictEqual(matchGlobPattern("**/*.py", document), false);
  assert.strictEqual(matchGlobPattern("", document), false);

  const { DidCreateFilesFeature } = require("vscode-languageclient/$test/common/fileOperations");
  const notifications: unknown[] = [];
  const feature = new DidCreateFilesFeature({
    code2ProtocolConverter: { asDidCreateFilesParams: (event: unknown) => event },
    middleware: {},
    sendNotification: (_type: unknown, event: unknown) => notifications.push(event),
  });
  feature.register({
    id: "geno-files",
    registerOptions: { filters: [{ pattern: { glob: "**/*.geno", options: { ignoreCase: true } } }] },
  });
  const genoFile = { scheme: "file", fsPath: "/src/Main.GENO" };
  await feature.send({ files: [genoFile, { scheme: "file", fsPath: "/src/main.py" }] });
  assert.deepStrictEqual(notifications, [{ files: [genoFile] }]);
  assert.throws(() => feature.register({
    id: "empty-glob",
    registerOptions: { filters: [{ pattern: { glob: "" } }] },
  }), /Invalid pattern/);
}

function testSyntaxHighlighting(): void {
  type Pattern = { name: string; match: string };
  const grammar = require("../syntaxes/geno.tmLanguage.json") as {
    repository: Record<string, { patterns: Pattern[] }>;
  };
  const numbers = grammar.repository.numbers.patterns;
  for (const [literal, kind] of [
    ["3.141_592", "float"], ["1e-6", "float"], ["1E+10", "float"], ["1_0.5e2_0", "float"],
    ["0o755", "integer.octal"], ["0O7_55", "integer.octal"], ["0xFF_FF", "integer.hex"],
    ["0b1010_0101", "integer.binary"], ["1_000_000", "integer"],
  ]) {
    const pattern = numbers.find(({ match }) => new RegExp(match).test(literal));
    assert.strictEqual(pattern?.name, `constant.numeric.${kind}.geno`, literal);
    assert.strictEqual(new RegExp(pattern!.match).exec(literal)?.[0], literal);
  }
  for (const invalid of ["0o8", "0x_FF", "1__2", "1_", "1e_2"]) {
    assert.ok(!numbers.some(({ match }) => new RegExp(match).test(invalid)), invalid);
  }
  const types = grammar.repository["builtin-types"].patterns;
  assert.ok(types.some(({ match }) => new RegExp(match).test("Bytes")));
  assert.ok(!types.some(({ match }) => new RegExp(match).test("BytesBuilder")));
}

async function main(): Promise<void> {
  testSyntaxHighlighting();
  await testLanguageClientFileFilters();
  const extension = require("./extension") as {
    activate(context: { subscriptions: unknown[] }): void;
    deactivate(): unknown;
  };
  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));

  // VS Code 1.91 has no TerminalState.shell; unknown shells use direct argv.
  runFile();
  assert.deepStrictEqual(createdTerminals, [{ name: "Geno", shellPath: "geno", shellArgs: ["run", "/tmp/main.geno"] }]);
  assert.strictEqual(disposedTerminals, 1);
  assert.deepStrictEqual(sentCommands, []);
  terminal.state = { shell: "/bin/zsh" };
  runFile();
  assert.deepStrictEqual(sentCommands, ["geno run '/tmp/main.geno'"]);
  assert.strictEqual(createdTerminals.length, 1, "known shells should reuse the terminal");
  terminal.state = { shell: null };
  runFile();
  assert.strictEqual(createdTerminals.length, 2, "non-string shell information must use direct argv");

  const doc = document();
  const key = doc.uri.toString();
  save(doc);
  complete(new Error("spawn geno ENOENT"));
  assert.match(diagnostics.get(key)![0].message, /ENOENT/, "launch failures must be visible");

  save(doc);
  save(doc);
  const stale = callbacks.shift()!;
  complete(null);
  stale(new Error("old"), "", "Type Error: main.geno:1:1: stale error");
  assert.deepStrictEqual(diagnostics.get(key), [], "older requests must not overwrite newer results");

  save(doc);
  doc.version++;
  change({ document: doc });
  complete(new Error("old"), "Type Error: main.geno:1:1: stale error");
  assert.ok(!diagnostics.has(key), "edits must invalidate in-flight diagnostics");

  save(doc);
  doc.isClosed = true;
  close(doc);
  complete(new Error("old"));
  assert.ok(!diagnostics.has(key), "closed files must stay cleared");

  doc.isClosed = false;
  save(doc);
  complete(new Error("check failed"), "Type Error: main.geno:999:999: error");
  assert.deepStrictEqual(diagnostics.get(key)![0].range, new Range(new Position(0, 3), new Position(0, 3)));

  save(document("untitled"));
  doc.isDirty = true;
  save(doc);
  assert.strictEqual(callbacks.length, 0, "virtual and dirty buffers must not be checked from disk");

  doc.isDirty = false;
  save(doc);
  diagnostics.clear();
  extension.deactivate();
  complete(new Error("old"));
  assert.strictEqual(diagnostics.size, 0, "deactivation must invalidate callbacks");

  let failedClientStops = 0;
  mockLsp = {
    LanguageClient: class {
      async start(): Promise<void> { throw new Error("spawn geno ENOENT"); }
      async stop(): Promise<void> {
        failedClientStops++;
        throw new Error("Client is not running and cannot be stopped");
      }
    },
  };
  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));
  save(doc);
  complete(new Error("spawn geno ENOENT"));
  assert.match(diagnostics.get(key)![0].message, /ENOENT/, "failed LSP startup must activate fallback diagnostics");
  await extension.deactivate();
  assert.strictEqual(failedClientStops, 0, "failed startup must not leave a client to stop on deactivation");

  let pendingClientStops = 0;
  mockLsp = {
    LanguageClient: class {
      start(): Promise<void> { return new Promise(() => {}); }
      isRunning(): boolean { return false; }
      async stop(): Promise<void> {
        pendingClientStops++;
        throw new Error("Client is not running and cannot be stopped");
      }
    },
  };
  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));
  await extension.deactivate();
  assert.strictEqual(pendingClientStops, 1, "deactivation must cancel a client whose initialization never completes");

  const launchedCommands: string[][] = [];
  const clients: Array<{ running: boolean; finishStart(): void }> = [];
  mockLsp = {
    TransportKind: { stdio: 0 },
    LanguageClient: class {
      running = false;
      finishStart = () => {};
      constructor(_id: string, _name: string, server: { command: string; args: string[]; transport?: number }) {
        // LanguageClient appends --stdio only when an executable's transport is explicit.
        launchedCommands.push([server.command, ...server.args, ...(server.transport === 0 ? ["--stdio"] : [])]);
        clients.push(this);
      }
      start(): Promise<void> {
        return new Promise((resolve) => {
          this.finishStart = () => { this.running = true; resolve(); };
        });
      }
      isRunning(): boolean { return this.running; }
      stop(): Promise<void> { this.running = false; return Promise.resolve(); }
    },
  };
  extension.activate({ subscriptions: [] });
  await extension.deactivate();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.strictEqual(clients.length, 0, "deactivation before import must prevent startup");

  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.strictEqual(clients.length, 1);
  assert.deepStrictEqual(launchedCommands[0], ["geno", "lsp"], "LSP launch must preserve the Geno CLI argument contract");
  await extension.deactivate();
  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.strictEqual(clients.length, 2);
  clients[1].finishStart();
  clients[0].finishStart();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.ok(!clients[0].running, "late cancelled startup must stop its own client");
  assert.ok(clients[1].running, "older startup must not stop a new activation's client");
  await extension.deactivate();
  console.log("All extension diagnostics tests passed.");
}

main().catch((error) => { console.error(error); process.exitCode = 1; }).finally(() => {
  loader._load = originalLoad;
});
