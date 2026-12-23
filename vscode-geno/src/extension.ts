import * as vscode from "vscode";
import { execFile } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import {
  formatLspStartupFailure,
  lspStartupFailureFromError,
} from "./lspStatus";

let diagnosticCollection: vscode.DiagnosticCollection;
let client: any; // LanguageClient (dynamically loaded)
let outputChannel: vscode.OutputChannel | undefined;
let executionFeaturesStarted = false;
let deactivated = false;
let runCount = 0;
let runExecution: vscode.TaskExecution | undefined;
let activationId: symbol | undefined;
const diagnosticRequests = new Map<string, symbol>();
// The diagnostics by file URI that each checked document's last run reported.
// An error in an imported file belongs to that file, not to the document.
type FileDiagnostics = Map<string, vscode.Diagnostic[]>;
const checkReports = new Map<string, FileDiagnostics>();
const DEFAULT_GENO_SERVER_PATH = "geno";

export function activate(context: vscode.ExtensionContext) {
  deactivated = false;
  activationId = Symbol("activation");
  outputChannel = vscode.window.createOutputChannel("Geno");
  context.subscriptions.push(outputChannel);

  // Register the "Run Geno File" command
  const runFileCmd = vscode.commands.registerCommand("geno.runFile", () => {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document.languageId !== "geno") {
      vscode.window.showErrorMessage("No active Geno file to run.");
      return;
    }
    if (!ensureTrustedWorkspace("Run Geno File")) {
      return;
    }
    void runFile(editor.document.uri);
  });
  context.subscriptions.push(runFileCmd);

  if (!vscode.workspace.isTrusted) {
    outputChannel.appendLine(
      "Workspace is untrusted; Geno execution features are disabled until trust is granted."
    );
    context.subscriptions.push(
      vscode.workspace.onDidGrantWorkspaceTrust(() => {
        startExecutionFeatures(context);
      })
    );
    return;
  }

  startExecutionFeatures(context);
}

async function runFile(uri: vscode.Uri): Promise<void> {
  const filePath = uri.fsPath;
  const folder =
    vscode.workspace.getWorkspaceFolder(uri) ??
    vscode.workspace.workspaceFolders?.[0];
  // A window without a folder accepts no working directory but this one.
  const cwd = folder?.uri.fsPath ?? os.homedir();
  // VS Code expands variables in a task, and ${command:...} runs a command.
  const expanded = [filePath, cwd].find((used) => used.includes("${"));
  if (expanded !== undefined) {
    void vscode.window.showErrorMessage(
      `Run Geno File cannot use a path that contains "\${": ${expanded}`
    );
    return;
  }

  // Like a rerun in a terminal, a new run replaces one that is still going.
  if (runExecution && vscode.tasks.taskExecutions.includes(runExecution)) {
    runExecution.terminate();
  }
  // A task starts Geno without a shell, so no file name needs quoting, and
  // its panel stays open after the program exits. VS Code does not start a
  // task whose definition is already running, so each run has its own.
  const task = new vscode.Task(
    { type: "geno", run: ++runCount },
    vscode.TaskScope.Workspace,
    "Geno",
    "geno",
    new vscode.ProcessExecution(getGenoServerPath(), ["run", filePath], { cwd }),
    []
  );
  task.presentationOptions = { focus: true, clear: true };
  runExecution = await vscode.tasks.executeTask(task);
}

function ensureTrustedWorkspace(action: string): boolean {
  if (vscode.workspace.isTrusted) {
    return true;
  }
  void vscode.window.showWarningMessage(
    `${action} is disabled until this workspace is trusted.`
  );
  outputChannel?.appendLine(
    `${action} skipped because the workspace is untrusted.`
  );
  return false;
}

function startExecutionFeatures(context: vscode.ExtensionContext): void {
  if (executionFeaturesStarted) {
    return;
  }
  executionFeaturesStarted = true;

  // Try to start the LSP client first; fall back to execFile-based diagnostics
  const currentActivation = activationId;
  tryStartLSP(context, currentActivation).then((started) => {
    if (started || deactivated || activationId !== currentActivation) {
      return; // LSP handles everything
    }

    // Fallback: execFile-based diagnostics
    diagnosticCollection =
      vscode.languages.createDiagnosticCollection("geno");
    context.subscriptions.push(diagnosticCollection);

    const onSave = vscode.workspace.onDidSaveTextDocument((document) => {
      if (document.languageId === "geno") {
        checkFile(document);
      }
    });
    context.subscriptions.push(onSave);

    const onOpen = vscode.workspace.onDidOpenTextDocument((document) => {
      if (document.languageId === "geno") {
        checkFile(document);
      }
    });
    context.subscriptions.push(onOpen);

    context.subscriptions.push(
      vscode.workspace.onDidCloseTextDocument((document) => {
        const uri = document.uri.toString();
        diagnosticRequests.delete(uri);
        publishReport(uri, new Map());
      }),
      vscode.workspace.onDidChangeTextDocument(({ document }) => {
        const uri = document.uri.toString();
        diagnosticRequests.delete(uri);
        // An edit also outdates what other documents' runs said about this one.
        checkReports.forEach((report) => report.delete(uri));
        publishReport(uri, new Map());
      })
    );

    vscode.workspace.textDocuments.forEach((document) => {
      if (document.languageId === "geno") {
        checkFile(document);
      }
    });
  });
}

export function deactivate(): Thenable<void> | undefined {
  deactivated = true;
  activationId = undefined;
  executionFeaturesStarted = false;
  diagnosticRequests.clear();
  checkReports.clear();
  if (diagnosticCollection) {
    diagnosticCollection.dispose();
  }
  if (client) {
    const stoppingClient = client;
    client = undefined;
    const wasRunning = stoppingClient.isRunning();
    return stoppingClient.stop().catch((error: unknown) => {
      // The Node client still terminates its process when stopping a pending
      // initialization rejects because the protocol connection is not ready.
      if (wasRunning) {
        throw error;
      }
    });
  }
  return undefined;
}

// ---------------------------------------------------------------------------
// LSP client
// ---------------------------------------------------------------------------

async function tryStartLSP(
  context: vscode.ExtensionContext,
  currentActivation: symbol | undefined
): Promise<boolean> {
  let startingClient: any; // LanguageClient (dynamically loaded)
  try {
    const { LanguageClient } = await import(
      "vscode-languageclient/node"
    );
    if (activationId !== currentActivation) {
      return false;
    }

    const serverOptions = {
      command: getGenoServerPath(),
      args: ["lsp"],
      // Executables use stdio by default; an explicit transport adds --stdio,
      // which the Geno CLI does not accept.
    };

    const fileEvents = vscode.workspace.createFileSystemWatcher(
      "**/{*.geno,*.gen,geno.toml,geno.lock}"
    );
    context.subscriptions.push(fileEvents);

    const clientOptions = {
      documentSelector: [{ scheme: "file", language: "geno" }],
      synchronize: { fileEvents },
    };

    startingClient = new LanguageClient(
      "genoLanguageServer",
      "Geno Language Server",
      serverOptions,
      clientOptions
    );
    client = startingClient;
    await startingClient.start();
    if (activationId !== currentActivation) {
      await startingClient.stop();
      return false;
    }
    context.subscriptions.push({ dispose: () => startingClient.stop() });
    return true;
  } catch (error) {
    if (client === startingClient) {
      client = undefined;
    }
    const failure = lspStartupFailureFromError(error);
    outputChannel?.appendLine(formatLspStartupFailure(failure));
    return false;
  }
}

// ---------------------------------------------------------------------------
// Fallback: execFile-based diagnostics
// ---------------------------------------------------------------------------

function getGenoServerPath(): string {
  const configuredPath = vscode.workspace
    .getConfiguration("geno")
    .get<string>("serverPath", DEFAULT_GENO_SERVER_PATH)
    .trim();
  return configuredPath || DEFAULT_GENO_SERVER_PATH;
}

function checkFile(document: vscode.TextDocument) {
  if (document.uri.scheme !== "file" || document.isClosed || document.isDirty) {
    return;
  }
  const filePath = document.uri.fsPath;
  const uri = document.uri.toString();
  const version = document.version;
  const request = Symbol(uri);
  diagnosticRequests.set(uri, request);

  execFile(
    getGenoServerPath(),
    ["check", filePath],
    { timeout: 10000 },
    (error, _stdout, stderr) => {
      if (
        deactivated ||
        document.isClosed ||
        document.version !== version ||
        diagnosticRequests.get(uri) !== request
      ) {
        return;
      }
      diagnosticRequests.delete(uri);
      const report: FileDiagnostics = new Map([[uri, []]]);

      if (error) {
        const lines = stderr.split("\n");
        for (const line of lines) {
          const parsed = parseDiagnosticLine(line, document);
          if (parsed) {
            const file = parsed.uri.toString();
            report.set(file, [...(report.get(file) ?? []), parsed.diagnostic]);
          }
        }

        if ([...report.values()].every((found) => found.length === 0)) {
          report.set(uri, [projectDiagnostic(stderr.trim() || error.message, document)]);
        }
      }

      publishReport(uri, report);
    }
  );
}

/** Replace what the last run on `checkedUri` reported, in every file it named. */
function publishReport(checkedUri: string, report: FileDiagnostics): void {
  const files = new Set([
    checkedUri,
    ...(checkReports.get(checkedUri)?.keys() ?? []),
    ...report.keys(),
  ]);
  if (report.size > 0) {
    checkReports.set(checkedUri, report);
  } else {
    checkReports.delete(checkedUri);
  }
  for (const file of files) {
    // Two open documents that import the same broken file both report it.
    const merged = new Map<string, vscode.Diagnostic>();
    let reported = false;
    for (const other of checkReports.values()) {
      const found = other.get(file);
      reported ||= found !== undefined;
      found?.forEach((diagnostic) => {
        const { line, character } = diagnostic.range.start;
        merged.set(`${line}:${character}:${diagnostic.message}`, diagnostic);
      });
    }
    const fileUri = vscode.Uri.parse(file);
    if (reported) {
      diagnosticCollection.set(fileUri, [...merged.values()]);
    } else {
      diagnosticCollection.delete(fileUri);
    }
  }
}

// Matches: "<file>:<line>:<col>: <ErrorType>: <message>"
// or:      "  <file>:<line>:<col>: <message>" (indented multi-error)
const ERROR_PATTERN =
  /^[\s]*(.+?):(\d+):(\d+):\s*(?:Type Error|Parse Error):\s*(.+)$/;

// Matches: "Type Error: <file>:<line>:<col>: <message>"
const ERROR_PATTERN_ALT =
  /^(?:Type|Parse|Lexer) Error:\s*(.+?):(\d+):(\d+):\s*(.+)$/;

// Matches indented sub-error lines: "  <file>:<line>:<col>: <message>"
const ERROR_PATTERN_SUB = /^\s+(.+?):(\d+):(\d+):\s*(.+)$/;

function realPath(file: string): string {
  try {
    return fs.realpathSync.native(file);
  } catch {
    return file;
  }
}

function sameFile(a: string, b: string): boolean {
  // Uri.file evens out the drive letter's case on Windows.
  return (
    vscode.Uri.file(realPath(a)).toString() ===
    vscode.Uri.file(realPath(b)).toString()
  );
}

function projectDiagnostic(
  stderr: string,
  document: vscode.TextDocument
): vscode.Diagnostic {
  const message =
    stderr
      .split("\n")
      .map((line) => line.trim())
      .find((line) => line.length > 0) ?? "geno check failed";
  const firstLine = document.lineAt(0).text;
  return new vscode.Diagnostic(
    new vscode.Range(
      new vscode.Position(0, 0),
      new vscode.Position(0, firstLine.length)
    ),
    message,
    vscode.DiagnosticSeverity.Error
  );
}

function parseDiagnosticLine(
  line: string,
  checked: vscode.TextDocument
): { uri: vscode.Uri; diagnostic: vscode.Diagnostic } | null {
  let match = line.match(ERROR_PATTERN);
  if (!match) {
    match = line.match(ERROR_PATTERN_ALT);
  }
  if (!match) {
    match = line.match(ERROR_PATTERN_SUB);
  }
  if (!match) {
    return null;
  }

  const [, file, lineText, columnText, message] = match;
  const start = new vscode.Position(
    Math.max(0, parseInt(lineText, 10) - 1),
    Math.max(0, parseInt(columnText, 10) - 1)
  );

  // `geno check` was given an absolute path, so it names each file by one, with
  // symbolic links resolved. The open document may have another spelling.
  let document: vscode.TextDocument | undefined = checked;
  if (path.isAbsolute(file) && !sameFile(file, checked.uri.fsPath)) {
    document = vscode.workspace.textDocuments.find(
      ({ uri }) => uri.scheme === "file" && sameFile(file, uri.fsPath)
    );
  }
  return {
    uri: document?.uri ?? vscode.Uri.file(file),
    diagnostic: new vscode.Diagnostic(
      // VS Code marks the word at an empty range in a file that is not open.
      document ? restOfLine(start, document) : new vscode.Range(start, start),
      message.trim(),
      vscode.DiagnosticSeverity.Error
    ),
  };
}

function restOfLine(
  start: vscode.Position,
  document: vscode.TextDocument
): vscode.Range {
  const line = Math.min(document.lineCount - 1, start.line);
  const lineLength = document.lineAt(line).text.length;
  return new vscode.Range(
    new vscode.Position(line, Math.min(lineLength, start.character)),
    new vscode.Position(line, lineLength)
  );
}
