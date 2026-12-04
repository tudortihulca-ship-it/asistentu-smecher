const { app, BrowserWindow, ipcMain, shell } = require("electron");
const path = require("path");
const fs = require("fs");
const http = require("http");
const net = require("net");
const crypto = require("crypto");
const { spawn, spawnSync } = require("child_process");

const ROOT = path.join(__dirname, "..");
const IS_PACKAGED = app.isPackaged;
const UI_INDEX = path.join(ROOT, "ui", "dist", "index.html");
const TOKEN = crypto.randomBytes(32).toString("hex");

const LOCAL_APP_DATA =
  process.env.LOCALAPPDATA ||
  path.join(process.env.USERPROFILE || ROOT, "AppData", "Local");
const DATA_DIR = IS_PACKAGED
  ? path.join(LOCAL_APP_DATA, "ACE", "data")
  : path.join(ROOT, "data");
const LOG_DIR = path.join(DATA_DIR, "logs");
const TRACE_PATH = path.join(LOG_DIR, "ai-trace.log");
const APP_LOG_PATH = path.join(LOG_DIR, "app.log");
const CONSOLE_SCRIPT = path.join(LOG_DIR, "ace-console.ps1");
const AI_CONSOLE_PID_PATH = path.join(LOG_DIR, "ai-console.pid");
const APP_CONSOLE_PID_PATH = path.join(LOG_DIR, "app-console.pid");

const CONSOLE_SCRIPT_CONTENT = `param(
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$LogPath,
    [Parameter(Mandatory = $true)][int]$WatchPid,
    [Parameter(Mandatory = $true)][string]$PidFile
)

$ErrorActionPreference = 'SilentlyContinue'
$Host.UI.RawUI.WindowTitle = $Title
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[System.IO.File]::WriteAllText($PidFile, [string]$PID)

Write-Host '==============================================================' -ForegroundColor DarkCyan
Write-Host "  $Title" -ForegroundColor Cyan
Write-Host "  $LogPath" -ForegroundColor DarkGray
Write-Host '  Live log - closes automatically when ACE exits.' -ForegroundColor DarkGray
Write-Host '==============================================================' -ForegroundColor DarkCyan
Write-Host ''

$position = 0
while (Get-Process -Id $WatchPid -ErrorAction SilentlyContinue) {
    if (Test-Path -LiteralPath $LogPath) {
        try {
            $stream = [System.IO.File]::Open($LogPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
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
Write-Host 'ACE closed - console exiting.' -ForegroundColor DarkGray
Start-Sleep -Milliseconds 400
`;

let mainWindow = null;
let backendProcess = null;
let backendReady = false;
let backendStopped = false;
let port = 8765;
const stoppedConsoles = new Set();

function log(message) {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  const stamp =
    `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ` +
    `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  const line = `[${stamp}] ${message}`;
  console.log(line);
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    fs.appendFileSync(APP_LOG_PATH, line + "\n", "utf8");
  } catch {
    /* logging must never crash the app */
  }
}

function workspaceDir() {
  if (!IS_PACKAGED) return path.join(ROOT, "workspace");
  return path.join(app.getPath("documents"), "ACE Workspace");
}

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

function prepareRuntime() {
  fs.mkdirSync(LOG_DIR, { recursive: true });
  fs.writeFileSync(TRACE_PATH, "", "utf8");
  fs.writeFileSync(APP_LOG_PATH, "", "utf8");
  for (const pidPath of [AI_CONSOLE_PID_PATH, APP_CONSOLE_PID_PATH]) {
    try {
      fs.unlinkSync(pidPath);
    } catch {
      /* no stale pid file */
    }
  }
}

function consolePidPath(kind) {
  return kind === "app" ? APP_CONSOLE_PID_PATH : AI_CONSOLE_PID_PATH;
}

function openConsole(kind) {
  if (process.platform !== "win32" || process.env.ACE_SMOKE === "1") return;
  // In development the terminal running `npm start` is the app console.
  if (kind === "app" && !IS_PACKAGED) return;
  const disabledVar = kind === "app" ? "ACE_NO_APP_CONSOLE" : "ACE_NO_AI_CONSOLE";
  if (process.env[disabledVar] === "1") return;

  const title = kind === "app" ? "ACE - App Console" : "ACE - AI Console";
  const logPath = kind === "app" ? APP_LOG_PATH : TRACE_PATH;
  const pidPath = consolePidPath(kind);
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    fs.writeFileSync(CONSOLE_SCRIPT, CONSOLE_SCRIPT_CONTENT, "utf8");
    try {
      fs.unlinkSync(pidPath);
    } catch {
      /* no stale pid file */
    }
    const child = spawn(
      "cmd.exe",
      [
        "/c",
        "start",
        title,
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        CONSOLE_SCRIPT,
        "-Title",
        title,
        "-LogPath",
        logPath,
        "-WatchPid",
        String(process.pid),
        "-PidFile",
        pidPath,
      ],
      { detached: true, stdio: "ignore", windowsHide: false }
    );
    child.on("error", (error) => {
      log(`[app] Could not open ${title}: ${error.message}`);
    });
    child.unref();
    log(`[app] ${title} opened`);
  } catch (error) {
    log(`[app] Could not open ${title}: ${error}`);
  }
}

function stopConsole(kind) {
  if (stoppedConsoles.has(kind)) return;
  stoppedConsoles.add(kind);
  if (process.platform !== "win32") return;
  const pidPath = consolePidPath(kind);
  try {
    if (!fs.existsSync(pidPath)) return;
    const pid = Number.parseInt(fs.readFileSync(pidPath, "utf8").trim(), 10);
    if (Number.isFinite(pid) && pid > 0 && pid !== process.pid) {
      spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
      });
    }
  } catch (error) {
    log(`[app] Could not close the ${kind} console: ${error}`);
  } finally {
    try {
      fs.unlinkSync(pidPath);
    } catch {
      /* already removed */
    }
  }
}

function stopConsoles() {
  stopConsole("app");
  stopConsole("ai");
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function runSmokeImage() {
  const evaluate = (code) => mainWindow.webContents.executeJavaScript(code, true);

  // Build a PNG in the renderer, upload it through the real composer flow, then
  // verify the preview <img> actually loads (catches CSP/URL/backend breakage).
  const uploaded = await evaluate(`
    (async () => {
      const canvas = document.createElement('canvas');
      canvas.width = 320; canvas.height = 120;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, 320, 120);
      ctx.fillStyle = '#000000';
      ctx.font = '28px sans-serif';
      ctx.fillText('SMOKE IMAGE 4242', 16, 70);
      const blob = await new Promise((r) => canvas.toBlob(r, 'image/png'));
      const file = new File([blob], 'smoke.png', { type: 'image/png' });
      const dt = new DataTransfer();
      dt.items.add(file);
      const area = document.querySelector('.composer textarea');
      if (!area) return { error: 'no textarea' };
      area.dispatchEvent(
        new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true })
      );
      for (let i = 0; i < 160; i += 1) {
        await new Promise((r) => setTimeout(r, 250));
        const chip = document.querySelector('.attachment-chip');
        if (!chip) continue;
        if (chip.classList.contains('error')) return { error: chip.innerText.trim() };
        if (chip.classList.contains('ready')) {
          const img = chip.querySelector('img.attachment-thumb');
          if (!img) return { error: 'no thumbnail element' };
          if (!img.complete) continue;
          if (img.naturalWidth === 0) {
            return { error: 'thumbnail failed to load (CSP or URL problem)' };
          }
          return { ok: true, width: img.naturalWidth, height: img.naturalHeight };
        }
      }
      return { error: 'upload did not finish' };
    })()
  `);
  log(`[smoke-image] ${JSON.stringify(uploaded)}`);

  // Second, harder check: the history path loads previews from
  // http://127.0.0.1:<port>/api/attachments/file. The composer thumbnail uses a
  // blob: URL, so only this check can catch a CSP/URL regression.
  const served = await evaluate(`
    (async () => {
      const cfg = await window.ace.getConfig();
      const base = 'http://127.0.0.1:' + cfg.port;
      const canvas = document.createElement('canvas');
      canvas.width = 200; canvas.height = 90;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#0b5fff'; ctx.fillRect(0, 0, 200, 90);
      const dataUrl = canvas.toDataURL('image/png');
      const res = await fetch(base + '/api/attachments/image', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-ace-token': cfg.token },
        body: JSON.stringify({ filename: 'served.png', data_url: dataUrl })
      });
      if (!res.ok) return { error: 'upload failed ' + res.status };
      const body = await res.json();
      const att = body.attachment;
      const url = base + '/api/attachments/file?path=' +
        encodeURIComponent(att.path) + '&token=' + encodeURIComponent(cfg.token);
      const loaded = await new Promise((resolve) => {
        const img = new Image();
        const timer = setTimeout(() => resolve({ ok: false, error: 'timed out' }), 15000);
        img.onload = () => { clearTimeout(timer); resolve({ ok: true, width: img.naturalWidth }); };
        img.onerror = () => { clearTimeout(timer); resolve({ ok: false, error: 'preview blocked or unreachable (CSP/URL)' }); };
        img.src = url;
      });
      if (!loaded.ok) return { error: loaded.error };
      return { ok: true, mime: att.mime, width: loaded.width };
    })()
  `);
  log(`[smoke-image] served preview: ${JSON.stringify(served)}`);
  return served;
}

async function runSmokeChat() {
  const evaluate = (code) => mainWindow.webContents.executeJavaScript(code, true);
  const smokePrompt =
    process.env.ACE_SMOKE_PROMPT || "Reply with exactly: ACE is alive";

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
        setter.call(area, ${JSON.stringify(smokePrompt)});
        area.dispatchEvent(new Event('input', { bubbles: true }));
        return 'typed';
      })()
    `);
    if (typed === "typed") break;
    await delay(500);
  }
  log(`[smoke-chat] ${typed}`);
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
  log(`[smoke-chat] ${clicked}`);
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
      log(`[smoke-chat] error: ${state.error}`);
      return;
    }
    if (state.latest) last = state.latest;
    if (!state.sending && state.latest) {
      log(`[smoke-chat] reply: ${state.latest}`);
      return;
    }
  }
  log(`[smoke-chat] timeout. last text: ${last}`);
}

function backendLaunch() {
  if (IS_PACKAGED) {
    const exe = path.join(process.resourcesPath, "backend", "ace-backend.exe");
    return { command: exe, args: [], cwd: path.dirname(exe) };
  }
  return {
    command: pythonExe(),
    args: ["-m", "app"],
    cwd: path.join(ROOT, "backend"),
  };
}

function pipeLines(stream, prefix) {
  let buffer = "";
  stream.on("data", (chunk) => {
    buffer += chunk.toString();
    let newline = buffer.indexOf("\n");
    while (newline >= 0) {
      const line = buffer.slice(0, newline).replace(/\r$/, "");
      buffer = buffer.slice(newline + 1);
      if (line.trim()) log(`${prefix} ${line}`);
      newline = buffer.indexOf("\n");
    }
  });
  stream.on("end", () => {
    if (buffer.trim()) log(`${prefix} ${buffer.trim()}`);
  });
}

async function startBackend() {
  port = await freePort();
  const launch = backendLaunch();
  const env = {
    ...process.env,
    ACE_PORT: String(port),
    ACE_TOKEN: TOKEN,
    ACE_DATA_DIR: DATA_DIR,
    ACE_WORKSPACE_DIR: workspaceDir(),
    PYTHONUNBUFFERED: "1",
  };
  log(`[backend] starting ${launch.command}`);
  backendProcess = spawn(launch.command, launch.args, {
    cwd: launch.cwd,
    env,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  pipeLines(backendProcess.stdout, "[backend]");
  pipeLines(backendProcess.stderr, "[backend]");
  backendProcess.on("error", (error) => {
    log(`[backend] spawn error: ${error.message}`);
  });
  backendProcess.on("exit", (code) => {
    backendReady = false;
    log(`[backend] exited with code ${code}`);
  });
  backendReady = await waitForHealth(IS_PACKAGED ? 30000 : 20000);
  log(`[backend] ${backendReady ? "ready" : "FAILED"} on 127.0.0.1:${port}`);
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
    log(`Could not stop backend: ${error}`);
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
    log(`[ui] failed to load (${code}): ${description}`);
  });

  const devUrl = process.env.ACE_DEV === "1" ? "http://127.0.0.1:5173" : null;
  if (devUrl) {
    mainWindow.loadURL(devUrl);
  } else {
    mainWindow.loadFile(UI_INDEX);
  }

  mainWindow.on("closed", () => {
    log("[app] window closed");
    mainWindow = null;
  });

  if (process.env.ACE_SMOKE === "1") {
    const chatSmoke = process.env.ACE_SMOKE_CHAT === "1";
    const imageSmoke = process.env.ACE_SMOKE_IMAGE === "1";
    mainWindow.webContents.once("did-finish-load", () => {
      // Never let a smoke run hang the app forever.
      setTimeout(() => app.exit(0), 120000);
      setTimeout(async () => {
        if (imageSmoke) {
          try {
            await runSmokeImage();
          } catch (error) {
            log(`[smoke-image] failed: ${error}`);
          }
        }
        if (chatSmoke) {
          try {
            await runSmokeChat();
          } catch (error) {
            log(`[smoke-chat] failed: ${error}`);
          }
        }
        try {
          const image = await mainWindow.webContents.capturePage();
          const fallbackName = chatSmoke
            ? "ui-chat-smoke.png"
            : imageSmoke
            ? "ui-image-smoke.png"
            : "ui-smoke.png";
          const target =
            process.env.ACE_SMOKE_PATH || path.join(DATA_DIR, fallbackName);
          fs.mkdirSync(path.dirname(target), { recursive: true });
          fs.writeFileSync(target, image.toPNG());
          log(`[smoke] captured ${target}`);
        } catch (error) {
          log(`[smoke] capture failed: ${error}`);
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
  version: app.getVersion(),
}));

app.whenReady().then(async () => {
  prepareRuntime();
  log(`[app] ACE v${app.getVersion()} starting (pid ${process.pid}, packaged=${IS_PACKAGED})`);
  log(`[app] data: ${DATA_DIR}`);
  openConsole("ai");
  openConsole("app");
  await startBackend();
  log(`[app] backend ${backendReady ? "ready" : "FAILED"} on port ${port}`);
  createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => {
  log("[app] all windows closed -> quit");
  stopConsoles();
  stopBackend();
  process.exit(0);
});

app.on("before-quit", () => {
  log("[app] before-quit -> stopping helpers");
  stopConsoles();
  stopBackend();
});

app.on("will-quit", (event) => {
  log("[app] will-quit -> hard exit");
  event.preventDefault();
  stopConsoles();
  stopBackend();
  process.exit(0);
});
