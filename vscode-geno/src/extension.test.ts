import * as assert from "node:assert";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import Module = require("node:module");
import * as oniguruma from "vscode-oniguruma";
import * as textmate from "vscode-textmate";

type Document = {
  uri: Uri;
  languageId: string;
  version: number;
  isClosed: boolean;
  isDirty: boolean;
  lineCount: number;
  lineAt(line: number): { text: string };
};
class Uri {
  constructor(public scheme: string, public fsPath: string) {}
  static file(fsPath: string): Uri { return new Uri("file", fsPath); }
  static parse(text: string): Uri { return Uri.file(text.replace(/^file:\/\//, "")); }
  toString(): string { return `${this.scheme}://${this.fsPath}`; }
}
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
class ProcessExecution {
  constructor(public process: string, public args: string[], public options: unknown) {}
}
class Task {
  presentationOptions = {};
  constructor(
    public definition: { type: string }, public scope: number, public name: string, public source: string,
    public execution: ProcessExecution, public problemMatchers: string[]
  ) {}
}
type Execution = { task: Task; terminate(): void };
const startedTasks: Execution[] = [];
const taskExecutions: Execution[] = [];
const errorMessages: string[] = [];
let workspaceFolders: { uri: Uri }[] | undefined;
const textDocuments: Document[] = [];
const vscode = {
  window: {
    activeTextEditor: { document: document() },
    showErrorMessage: (message: string) => { errorMessages.push(message); },
    createOutputChannel: () => ({ ...disposable, appendLine() {} }),
  },
  tasks: {
    taskExecutions,
    executeTask: async (task: Task) => {
      const execution = { task, terminate() { taskExecutions.splice(taskExecutions.indexOf(execution), 1); } };
      startedTasks.push(execution);
      taskExecutions.push(execution);
      return execution;
    },
  },
  commands: { registerCommand: (_name: string, callback: () => void) => { runFile = callback; return disposable; } },
  workspace: {
    isTrusted: true,
    textDocuments,
    getWorkspaceFolder: (uri: Uri) => workspaceFolders?.find((folder) => uri.fsPath.startsWith(folder.uri.fsPath)),
    get workspaceFolders() { return workspaceFolders; },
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
  Position, Range, Diagnostic, ProcessExecution, Task, Uri,
  TaskScope: { Workspace: 2 },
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

function document(scheme = "file", fsPath = "/tmp/main.geno"): Document {
  return {
    uri: new Uri(scheme, fsPath),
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

async function testTokenization(): Promise<void> {
  const wasm = fs.readFileSync(require.resolve("vscode-oniguruma/release/onig.wasm"));
  await oniguruma.loadWASM(wasm);
  const file = path.join(__dirname, "..", "syntaxes", "geno.tmLanguage.json");
  const registry = new textmate.Registry({
    onigLib: Promise.resolve({
      createOnigScanner: (patterns) => new oniguruma.OnigScanner(patterns),
      createOnigString: (text) => new oniguruma.OnigString(text),
    }),
    loadGrammar: async () => textmate.parseRawGrammar(fs.readFileSync(file, "utf8"), file),
  });
  const grammar = await registry.loadGrammar("source.geno");
  // Each construct must end where the lexer ends it: the code after it is code.
  for (const source of [
    "/* see https://example.com/spec */",
    "/* a /* b */",
    "/* one\n// two\n*/",
    "// a /* b",
    'let s = """5" pipe"""',
    'let s = """a "quoted" word\n\\"""',
    'let s = ""',
    'let s = "a \\" b // c /* d"',
    'let s = f"a \\" {join(xs, ", ")} {f"{x}"} /* b"',
    'let s = "not closed yet',
    'let s = f"not closed yet',
  ]) {
    let stack = textmate.INITIAL;
    for (const line of [...source.split("\n"), "func after() -> Int"]) {
      const { tokens, ruleStack } = grammar!.tokenizeLine(line, stack);
      stack = ruleStack;
      if (line.startsWith("func")) {
        assert.deepStrictEqual(tokens[0].scopes, ["source.geno", "storage.type.function.geno"], source);
      }
    }
  }
  const sameLine = grammar!.tokenizeLine("/* a // b */ let", textmate.INITIAL).tokens;
  assert.deepStrictEqual(sameLine[sameLine.length - 1].scopes, ["source.geno", "storage.type.geno"]);
}

function testIndentation(): void {
  const { indentationRules, folding } = require("../language-configuration.json") as {
    indentationRules: { increaseIndentPattern: string };
    folding?: unknown;
  };
  const increase = new RegExp(indentationRules.increaseIndentPattern);
  for (const line of [
    "func f(x: Int) -> Int", "export func f(x: Int) -> Int", "async func f() -> Int",
    "@no_example func f() -> Int", '@untested("reads (a file)") async func f() -> Int',
    'export @untested("no \\") host") func f() -> Int', "    if x > 5 then", "    else", "    else if x > 1 then",
    "    if y == match x with | _ -> 1 end match then", "    let y = match x with", "        | Some(x) -> if x then",
    "for x in xs do", "while true do", "trait Show", "impl Show for Shape", 'test "adds"',
    'func the_end() -> String // up to "end"',
  ]) {
    assert.ok(increase.test(line), `a block starts after: ${line}`);
  }
  for (const line of [
    "if x > 5 then return 1 end if", "else return 2 end if", "for x in xs do print(x) end for",
    "func f() -> Int return 1 end func", "    end if", "end func f", "    let y = 1", "    return x",
    "extern func now() -> Int", "export type Shape = Circle(r: Float)", "@no_example", "// first this, then",
    "let functor = 1", 'print("with")',
  ]) {
    assert.ok(!increase.test(line), `no block starts after: ${line}`);
  }
  // Marker lines cannot tell a one-line block or a trait's signature from an
  // open block, so folding follows the indentation.
  assert.strictEqual(folding, undefined);
}

async function testRunFile(): Promise<void> {
  const run = async (fsPath: string) => {
    vscode.window.activeTextEditor.document = document("file", fsPath);
    runFile();
    await new Promise<void>((resolve) => setImmediate(resolve));
  };
  // Geno is started without a shell, so every name is passed on as it is.
  const names = ["main", "it's", "don\u2019t", "a\\'; echo INJECTED; #", "$(whoami) `id`", 'a" & calc & "'];
  for (const name of names) {
    await run(`/tmp/${name}.geno`);
    const { task } = startedTasks[startedTasks.length - 1];
    assert.ok(task.execution instanceof ProcessExecution);
    assert.strictEqual(task.execution.process, "geno");
    assert.deepStrictEqual(task.execution.args, ["run", `/tmp/${name}.geno`]);
    assert.deepStrictEqual(task.execution.options, { cwd: os.homedir() }, "an empty window refuses any other cwd");
    assert.deepStrictEqual(taskExecutions.map((execution) => execution.task), [task], "a run replaces the last one");
  }
  assert.strictEqual(startedTasks.length, names.length);
  const definitions = startedTasks.map(({ task }) => JSON.stringify(task.definition));
  assert.strictEqual(new Set(definitions).size, names.length, "VS Code does not start a running definition again");

  workspaceFolders = ["/tmp/a", "/tmp/b"].map((folder) => ({ uri: Uri.file(folder) }));
  for (const [file, cwd] of [["/tmp/b/src/main.geno", "/tmp/b"], ["/elsewhere/main.geno", "/tmp/a"]]) {
    await run(file);
    assert.deepStrictEqual(startedTasks[startedTasks.length - 1].task.execution.options, { cwd });
  }
  workspaceFolders = undefined;

  const started = startedTasks.length;
  await run("/tmp/${command:workbench.action.quit}/main.geno");
  assert.strictEqual(startedTasks.length, started, "VS Code would run a command named in a task argument");
  assert.match(errorMessages[0], /cannot use a path that contains "\$\{"/);
}

function testImportedFileDiagnostics(): void {
  const located = (path: string) => (diagnostics.get(`file://${path}`) ?? []).map(({ range, message }) =>
    [range.start.line, range.start.character, range.end.line, range.end.character, message]);
  const [main, other, util] = ["main", "other", "Util"].map((name) => document("file", `/tmp/geno-test/${name}.geno`));
  const broken = (name: string, line = 1) => `/tmp/geno-test/${name}.geno:${line}:2: broken`;
  const failed = new Error("check failed");

  save(main);
  complete(failed, `Type Error: ${broken("Util", 3)}\n      s.upper()\n        ^\nType Error: ${broken("main")}`);
  assert.deepStrictEqual(located("/tmp/geno-test/Util.geno"), [[2, 1, 2, 1, "broken"]]);
  assert.deepStrictEqual(located("/tmp/geno-test/main.geno"), [[0, 1, 0, 3, "broken"]]);

  save(other);
  complete(failed, `Parse Errors (1 errors):\n  ${broken("Util", 3)}`);
  assert.deepStrictEqual(located("/tmp/geno-test/other.geno"), []);
  assert.strictEqual(located("/tmp/geno-test/Util.geno").length, 1, "two reports of one error are shown once");
  save(main);
  complete(null);
  assert.strictEqual(located("/tmp/geno-test/Util.geno").length, 1, "the other document still reports it");
  close(other);
  assert.ok(!diagnostics.has("file:///tmp/geno-test/Util.geno"), "closing the last reporter clears the imported file");

  textDocuments.push(util);
  save(main);
  complete(failed, `Type Error: ${broken("Util")}`);
  assert.deepStrictEqual(located("/tmp/geno-test/Util.geno"), [[0, 1, 0, 3, "broken"]]);
  change({ document: util });
  assert.ok(!diagnostics.has("file:///tmp/geno-test/Util.geno"), "an edit outdates another document's report");
  textDocuments.pop();
  close(main);

  // The CLI resolves symbolic links; the open document keeps its own path.
  const directory = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "geno-links-")));
  try {
    fs.mkdirSync(path.join(directory, "real"));
    fs.writeFileSync(path.join(directory, "real", "main.geno"), "");
    fs.symlinkSync(path.join(directory, "real"), path.join(directory, "link"), "junction");
    const linked = document("file", path.join(directory, "link", "main.geno"));
    save(linked);
    complete(failed, `Type Error: ${path.join(directory, "real", "main.geno")}:1:2: broken`);
    assert.strictEqual(diagnostics.get(linked.uri.toString())?.length, 1);
    close(linked);
  } finally {
    fs.rmSync(directory, { recursive: true });
  }
  assert.strictEqual(diagnostics.size, 0);
}

async function main(): Promise<void> {
  testSyntaxHighlighting();
  await testTokenization();
  testIndentation();
  await testLanguageClientFileFilters();
  const extension = require("./extension") as {
    activate(context: { subscriptions: unknown[] }): void;
    deactivate(): unknown;
  };
  extension.activate({ subscriptions: [] });
  await new Promise<void>((resolve) => setImmediate(resolve));

  await testRunFile();
  testImportedFileDiagnostics();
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
