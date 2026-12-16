$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'The .venv folder is missing. Run scripts\setup.ps1 first.' }
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'node_modules\electron'))) { throw 'Desktop packages are missing. Run scripts\setup.ps1 without -SkipDesktop.' }

# Build tools log to stderr. Windows PowerShell turns captured stderr into errors, so stderr
# is shown as plain text and only the exit code decides success.
function Invoke-Native([string]$File, [string[]]$Arguments, [string]$Failure) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $File @Arguments 2>&1 | ForEach-Object { "$_" } }
    finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw $Failure }
}

Push-Location $root
try {
    $exclude = @('PyQt5','PyQt6','PySide2','PySide6','torch','tensorflow','matplotlib','scipy','IPython','notebook','pytest','pyarrow','numba','llvmlite','dask','distributed','xarray','bokeh','panel','plotly','altair','sphinx','statsmodels','sklearn','skimage','nbconvert','nbformat','jupyter','botocore','boto3','intake','h5py','tables','sympy','seaborn') | ForEach-Object { '--exclude-module'; $_ }
    # Pydantic AI and several of its dependencies read their own package metadata when imported.
    $pyInstallerArguments = @('-m', 'PyInstaller', '--noconfirm', '--onedir', '--name', 'backend', '--distpath', 'desktop-build', '--workpath', 'desktop-build/work', '--paths', 'castorice_backend', '--collect-data', 'jieba', '--recursive-copy-metadata', 'pydantic_ai_slim') + $exclude + @('desktop/backend_entry.py')
    Invoke-Native $python $pyInstallerArguments 'Backend build failed'
    $pythonBase = & $python -c 'import sys; print(sys.base_prefix)'
    foreach ($dll in @('libssl-3-x64.dll', 'libcrypto-3-x64.dll')) {
        $source = Join-Path $pythonBase "Library\bin\$dll"
        if (Test-Path -LiteralPath $source) { Copy-Item -LiteralPath $source -Destination "desktop-build\backend\_internal\$dll" -Force }
    }
    Push-Location castorice_vue
    try { Invoke-Native 'npm.cmd' @('run', 'build') 'Frontend build failed' } finally { Pop-Location }
    Push-Location desktop
    try { Invoke-Native 'npm.cmd' @('run', 'pack') 'Desktop build failed' } finally { Pop-Location }
} finally { Pop-Location }
