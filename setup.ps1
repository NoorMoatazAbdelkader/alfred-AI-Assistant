# Installs everything Alfred needs inside this folder, plus the AI models. Safe to run again.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
function Test-Exit($what) { if ($LASTEXITCODE) { throw "$what failed (code $LASTEXITCODE)" } }

$env:UV_PYTHON_INSTALL_DIR = "$PSScriptRoot\.python"
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { throw 'uv is missing. Run: winget install astral-sh.uv   then open a new terminal.' }
& $uv sync --frozen --no-dev; Test-Exit 'Installing the Python packages'

$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) { $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
if (-not (Test-Path $ollama)) { throw 'Ollama is missing. Run: winget install Ollama.Ollama   then run this again.' }
& "$PSScriptRoot\.venv\Scripts\python.exe" -c "from alfred.brain import ensure_ollama; ensure_ollama()"; Test-Exit 'Starting Ollama'
& $ollama pull qwen3.5:9b; Test-Exit 'Downloading the language model'
& "$PSScriptRoot\.venv\Scripts\python.exe" -c "from alfred.voice import Listener, Speaker; s = Speaker(None); s._load_backup(); s.load(); Listener(*[None] * 6).load()"; Test-Exit 'Downloading the voice and hearing models'

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\Alfred.lnk")
$shortcut.TargetPath = "$PSScriptRoot\.venv\Scripts\pythonw.exe"
$shortcut.Arguments = '-m alfred'
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.IconLocation = "$PSScriptRoot\alfred\flower.ico"
$shortcut.Save()
Write-Host 'Done. Start Alfred with the shortcut on your desktop.'
