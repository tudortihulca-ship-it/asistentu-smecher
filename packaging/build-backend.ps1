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

    Write-Output "Backend built: build\backend-dist\ace-backend\ace-backend.exe"
}
finally {
    Pop-Location
}
