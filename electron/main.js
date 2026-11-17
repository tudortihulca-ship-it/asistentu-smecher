const { app, BrowserWindow, ipcMain, shell } = require("electron");
const path = require("path");
const fs = require("fs");
const http = require("http");
const net = require("net");
const crypto = require("crypto");
const { spawn, spawnSync } = require("child_process");

const ROOT = path.join(__dirname, "..");
const UI_INDEX = path.join(ROOT, "ui", "dist", "index.html");
const TOKEN = crypto.randomBytes(32).toString("hex");
const TRACE_PATH = path.join(ROOT, "data", "logs", "ai-trace.log");
const CONSOLE_SCRIPT = path.join(ROOT, "data", "logs", "ai-console.ps1");
const CONSOLE_PID_PATH = path.join(ROOT, "data", "logs", "ai-console.pid");

const AI_CONSOLE_SCRIPT = `param(
    [Parameter(Mandatory = $true)][string]$TracePath,
    [Parameter(Mandatory = $true)][int]$WatchPid,
    [Parameter(Mandatory = $true)][string]$PidFile
)

$ErrorActionPreference = 'SilentlyContinue'
$Host.UI.RawUI.WindowTitle = 'ACE - AI Console'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[System.IO.File]::WriteAllText($PidFile, [string]$PID)

Write-Host '==============================================================' -ForegroundColor DarkCyan
Write-Host '  ACE AI console' -ForegroundColor Cyan
Write-Host '  Model requests, streamed tokens, tool calls and timings' -ForegroundColor DarkGray
Write-Host '  Closes automatically when ACE exits.' -ForegroundColor DarkGray
Write-Host '==============================================================' -ForegroundColor DarkCyan
Write-Host ''

$position = 0
while (Get-Process -Id $WatchPid -ErrorAction SilentlyContinue) {
    if (Test-Path -LiteralPath $TracePath) {
        try {
            $stream = [System.IO.File]::Open($TracePath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
            $reader = $null
            try {
                if ($stream.Length -lt $position) { $position = 0 }
                if ($stream.Length -gt $position) {
                    $stream.Position = $position
                    $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
                    $text = $reader.ReadToEnd()
                    $position = $stream.Position
                    Write-Host -NoNewline $text
                }
            }
            finally {
                if ($reader -ne $null) { $reader.Dispose() }
                $stream.Dispose()
            }
        }
        catch { }
    }
    Start-Sleep -Milliseconds 200
}

Write-Host ''
Write-Host 'ACE closed - AI console exiting.' -ForegroundColor DarkGray
Start-Sleep -Milliseconds 400
`;

let mainWindow = null;
let backendProcess = null;
let backendReady = false;
let backendStopped = false;
let aiConsoleStopped = false;
let port = 8765;

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const chosen = server.address().port;
      server.close(() => resolve(chosen));
    });
  });
}

function pythonExe() {
  const venv = path.join(ROOT, ".venv", "Scripts", "python.exe");
  if (fs.existsSync(venv)) return venv;
  const posix = path.join(ROOT, ".venv", "bin", "python");
  if (fs.existsSync(posix)) return posix;
  return process.platform === "win32" ? "python" : "python3";
}

function waitForHealth(timeoutMs = 20000) {
  const start = Date.now();
  return new Promise((resolve) => {
    const attempt = () => {
      const request = http.get(
        { host: "127.0.0.1", port, path: "/health", timeout: 1500 },
        (response) => {
          response.resume();
          if (response.statusCode === 200) {
            resolve(true);
            return;
          }
          retry();
        }
      );
      request.on("error", retry);
      request.on("timeout", () => {
        request.destroy();
        retry();
      });
    };
    const retry = () => {
      if (Date.now() - start > timeoutMs) {
        resolve(false);
        return;
      }
      setTimeout(attempt, 350);
    };
    attempt();
  });
}

function prepareTrace() {
  fs.mkdirSync(path.dirname(TRACE_PATH), { recursive: true });
  fs.writeFileSync(TRACE_PATH, "", "utf8");
  try {
    fs.unlinkSync(CONSOLE_PID_PATH);
  } catch {
    /* no stale pid file */
  }
}

function openAiConsole() {
  if (
    process.platform !== "win32" ||
    process.env.ACE_NO_AI_CONSOLE === "1" ||
    process.env.ACE_SMOKE === "1"
  ) {
    return;
  }
  try {
    fs.mkdirSync(path.dirname(CONSOLE_SCRIPT), { recursive: true });
    fs.writeFileSync(CONSOLE_SCRIPT, AI_CONSOLE_SCRIPT, "utf8");
    const child = spawn(
      "cmd.exe",
      [
        "/c",
        "start",
        "ACE AI Console",
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        CONSOLE_SCRIPT,
        "-TracePath",
        TRACE_PATH,
        "-WatchPid",
        String(process.pid),
        "-PidFile",
        CONSOLE_PID_PATH,
      ],
      { detached: true, stdio: "ignore", windowsHide: false }
    );
    child.on("error", (error) => {
      console.error("[app] Could not open the AI console:", error.message);
    });
    child.unref();
    console.log("[app] AI console opened");
  } catch (error) {
    console.error("[app] Could not open the AI console:", error);
  }
}

function stopAiConsole() {
  if (aiConsoleStopped) return;
  aiConsoleStopped = true;
  if (process.platform !== "win32") return;
  try {
    if (!fs.existsSync(CONSOLE_PID_PATH)) return;
    const pid = Number.parseInt(fs.readFileSync(CONSOLE_PID_PATH, "utf8").trim(), 10);
    if (Number.isFinite(pid) && pid > 0 && pid !== process.pid) {
      spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
    }
  } catch (error) {
    console.error("[app] Could not close the AI console:", error);
  } finally {
    try {
      fs.unlinkSync(CONSOLE_PID_PATH);
    } catch {
      /* already removed */
    }
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function runSmokeChat() {
  const evaluate = (code) => mainWindow.webContents.executeJavaScript(code, true);

  let typed = "no textarea";
  for (let attempt = 0; attempt < 20; attempt += 1) {
    typed = await evaluate(`
      (() => {
        const area = document.querySelector('.composer textarea');
        if (!area) return 'no textarea';
        const setter = Object.getOwnPropertyDescriptor(
          window.HTMLTextAreaElement.prototype,
          'value'
        ).set;
        setter.call(area, 'Reply with exactly: ACE is alive');
        area.dispatchEvent(new Event('input', { bubbles: true }));
        return 'typed';
      })()
    `);
    if (typed === "typed") break;
    await delay(500);
  }
  console.log(`[smoke-chat] ${typed}`);
  if (typed !== "typed") return;

  await delay(400);
  const clicked = await evaluate(`
    (() => {
      const button = [...document.querySelectorAll('.composer button')].find(
        (node) => node.textContent.trim() === 'Send'
      );
      if (!button) return 'no send button';
      if (button.disabled) return 'send disabled';
      button.click();
      return 'sent';
    })()
  `);
  console.log(`[smoke-chat] ${clicked}`);
  if (clicked !== "sent") return;

  const deadline = Date.now() + 240000;
  let last = "";
  while (Date.now() < deadline) {
    await delay(1500);
    const state = await evaluate(`
      (() => {
        const error = document.querySelector('.error-banner');
        const stop = [...document.querySelectorAll('.composer button')].some(
          (node) => node.textContent.trim() === 'Stop'
        );
        const bubbles = [...document.querySelectorAll('.msg.assistant .markdown')];
        const latest = bubbles.length
          ? bubbles[bubbles.length - 1].innerText.trim()
          : '';
        return {
          error: error ? error.innerText.trim() : '',
          sending: stop,
          latest
        };
      })()
    `);
    if (state.error) {
      console.log(`[smoke-chat] error: ${state.error}`);
      return;
    }
    if (state.latest) last = state.latest;
    if (!state.sending && state.latest) {
      console.log(`[smoke-chat] reply: ${state.latest}`);
      return;
    }
  }
  console.log(`[smoke-chat] timeout. last text: ${last}`);
}

async function startBackend() {
  port = await freePort();
  const env = {
    ...process.env,
    ACE_PORT: String(port),
    ACE_TOKEN: TOKEN,
    PYTHONUNBUFFERED: "1",
  };
  backendProcess = spawn(pythonExe(), ["-m", "app"], {
    cwd: path.join(ROOT, "backend"),
    env,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  backendProcess.stdout.on("data", (chunk) => {
    process.stdout.write(`[backend] ${chunk}`);
  });
  backendProcess.stderr.on("data", (chunk) => {
    process.stderr.write(`[backend] ${chunk}`);
  });
  backendProcess.on("exit", (code) => {
    backendReady = false;
    console.log(`[backend] exited with code ${code}`);
  });
  backendReady = await waitForHealth();
  console.log(
    `[backend] ${backendReady ? "ready" : "FAILED"} on 127.0.0.1:${port}`
  );
}

function stopBackend() {
  if (backendStopped) return;
  backendStopped = true;
  if (!backendProcess || !backendProcess.pid) return;
  const pid = backendProcess.pid;
  backendProcess = null;
  try {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
    } else {
      process.kill(pid, "SIGTERM");
    }
  } catch (error) {
    console.error("Could not stop backend:", error);
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1340,
    height: 880,
    minWidth: 1000,
    minHeight: 640,
    backgroundColor: "#0b0d12",
    title: "ACE",
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWindow.once("ready-to-show", () => {
    mainWindow.show();
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://") || url.startsWith("http://")) {
      shell.openExternal(url);
    }
    return { action: "deny" };
  });

  mainWindow.webContents.on("did-fail-load", (_event, code, description) => {
    console.error(`[ui] failed to load (${code}): ${description}`);
  });

  const devUrl = process.env.ACE_DEV === "1" ? "http://127.0.0.1:5173" : null;
  if (devUrl) {
    mainWindow.loadURL(devUrl);
  } else {
    mainWindow.loadFile(UI_INDEX);
  }

  mainWindow.on("closed", () => {
    console.log("[app] window closed");
    mainWindow = null;
  });

  if (process.env.ACE_SMOKE === "1") {
    const chatSmoke = process.env.ACE_SMOKE_CHAT === "1";
    mainWindow.webContents.once("did-finish-load", () => {
      setTimeout(async () => {
        if (chatSmoke) {
          try {
            await runSmokeChat();
          } catch (error) {
            console.error("[smoke-chat] failed:", error);
          }
        }
        try {
          const image = await mainWindow.webContents.capturePage();
          const fallbackName = chatSmoke ? "ui-chat-smoke.png" : "ui-smoke.png";
          const target =
            process.env.ACE_SMOKE_PATH || path.join(ROOT, "data", fallbackName);
          fs.mkdirSync(path.dirname(target), { recursive: true });
          fs.writeFileSync(target, image.toPNG());
          console.log(`[smoke] captured ${target}`);
        } catch (error) {
          console.error("[smoke] capture failed:", error);
        }
        setTimeout(() => app.quit(), 400);
      }, 4000);
    });
  }
}

ipcMain.handle("ace:config", () => ({
  port,
  token: TOKEN,
  backendReady,
  version: "0.1.0",
}));

app.whenReady().then(async () => {
  console.log(`[app] ACE v0.1.0 starting (pid ${process.pid})`);
  prepareTrace();
  openAiConsole();
  await startBackend();
  console.log(`[app] backend ${backendReady ? "ready" : "FAILED"} on port ${port}`);
  createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  console.log("[app] all windows closed -> quit");
  stopAiConsole();
  stopBackend();
  process.exit(0);
});

app.on("before-quit", () => {
  console.log("[app] before-quit -> stopping helpers");
  stopAiConsole();
  stopBackend();
});

app.on("will-quit", (event) => {
  console.log("[app] will-quit -> hard exit");
  event.preventDefault();
  stopAiConsole();
  stopBackend();
  process.exit(0);
});
