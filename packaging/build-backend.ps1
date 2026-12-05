# Builds the standalone ACE backend with PyInstaller.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $pyinstaller = Join-Path $root '.venv\Scripts\pyinstaller.exe'
    if (-not (Test-Path $pyinstaller)) {
        throw "PyInstaller is not installed. Run: .venv\Scripts\python.exe -m pip install pyinstaller"
    }

    & $pyinstaller `
        --noconfirm `
        --clean `
        --onedir `
        --name ace-backend `
        --distpath 'build\backend-dist' `
        --workpath 'build\pyinstaller' `
        --specpath 'build' `
        --paths 'backend' `
        --collect-submodules 'uvicorn' `
        --collect-submodules 'keyring' `
        --collect-submodules 'win32ctypes' `
        --collect-submodules 'rapidocr_onnxruntime' `
        --collect-data 'rapidocr_onnxruntime' `
        --collect-submodules 'onnxruntime' `
        --hidden-import 'PIL._tkinter_finder' `
        --hidden-import 'pillow_heif' `
        'packaging\backend_entry.py'

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    # grep is backed by ripgrep. It ships as a Windows wheel, so the binary is in
    # .venv\Scripts and is not a Python module PyInstaller would find by itself.
    # Copy it beside the frozen backend so _rg_path() locates it at runtime; done
    # as a required step rather than best-effort, because a build that silently
    # loses it falls back to a much slower pure-Python search.
    $rgSource = Join-Path $root '.venv\Scripts\rg.exe'
    if (-not (Test-Path $rgSource)) {
        throw "ripgrep binary missing: $rgSource. Run: .venv\Scripts\python.exe -m pip install ripgrep"
    }
    $distDir = Join-Path $root 'build\backend-dist\ace-backend'
    Copy-Item -LiteralPath $rgSource -Destination (Join-Path $distDir 'rg.exe') -Force
    Write-Output "Bundled ripgrep: $distDir\rg.exe"

    Write-Output "Backend built: build\backend-dist\ace-backend\ace-backend.exe"
}
finally {
    Pop-Location
}
