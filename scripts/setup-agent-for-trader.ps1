# Creates the "Agent for Trader" Claude Code project on Windows and installs
# the day-trader skills (from your downloaded zip) plus the boursa-kuwait skill.
#
# Run in PowerShell:
#   powershell -ExecutionPolicy Bypass -File setup-agent-for-trader.ps1
# Optional parameters:
#   -Zip     "C:\Users\dalal\Downloads\day-trader-skill-main.zip"
#   -Project "C:\Users\dalal\Documents\Agent for Trader"

param(
    [string]$Zip = "$HOME\Downloads\day-trader-skill-main.zip",
    [string]$Project = "$HOME\Documents\Agent for Trader"
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $Zip)) { throw "Zip not found: $Zip" }

# 1. Project folder and skills folder
$Skills = Join-Path $Project ".claude\skills"
New-Item -ItemType Directory -Force -Path $Skills | Out-Null

# 2. Unzip and copy the 11 trader-* skills
$Tmp = Join-Path $env:TEMP "day-trader-skill-unzip"
if (Test-Path $Tmp) { Remove-Item -Recurse -Force $Tmp }
Expand-Archive -Path $Zip -DestinationPath $Tmp -Force
$Src = Get-ChildItem $Tmp -Directory | Select-Object -First 1
$TraderDirs = Get-ChildItem $Src.FullName -Directory -Filter "trader-*"
if ($TraderDirs.Count -eq 0) { throw "No trader-* folders inside $Zip" }
$TraderDirs | ForEach-Object { Copy-Item -Recurse -Force $_.FullName $Skills }
Copy-Item -Force (Join-Path $Src.FullName "LICENSE") (Join-Path $Skills "DAY-TRADER-SKILL-LICENSE")
Remove-Item -Recurse -Force $Tmp
Write-Host "Installed $($TraderDirs.Count) trader skills."

# 3. boursa-kuwait skill from GitHub (public repo dralmujamed-glitch/Hesham)
$Raw = "https://raw.githubusercontent.com/dralmujamed-glitch/Hesham/refs/heads/claude/busy-goodall-lfbqw5/.claude/skills/boursa-kuwait"
$Kw = Join-Path $Skills "boursa-kuwait"
New-Item -ItemType Directory -Force -Path (Join-Path $Kw "tests") | Out-Null
foreach ($f in @("SKILL.md", "kw.py", "config.example.json", "tests/test_kw.py", "tests/make_fixture.py")) {
    Invoke-WebRequest -UseBasicParsing -Uri "$Raw/$f" -OutFile (Join-Path $Kw ($f -replace "/", "\"))
}
Write-Host "Installed boursa-kuwait."

# 4. Project instructions for Claude
$Claude = @'
# Agent for Trader

Day-trading research desk for Professor Hesham I. Almujamed.

## Skills
- US stocks: /trader-scanner -> /trader-news -> /trader-entry -> /trader-exit ->
  /trader-timemachine -> /trader-budget -> /trader-risk -> /trader-broker (paper by default).
- Boursa Kuwait (any .KW ticker: KFH, NBK, ZAIN, BOUBYAN ...): use /boursa-kuwait, never the
  trader-* tools (they assume New York hours, USD, and rewrite KFH.KW to KFH-KW).
- Shariah: /boursa-kuwait shariah (AAOIFI Standard No. 21 ratios + purification) for any market.

## Rules
- On Windows the Python command is `python` or `py`, not `python3`.
- Kuwaiti prices in fils with KWD alongside; never in dollars.
- Never place an order without the user's explicit yes. Paper trading by default.
- Say "matched a rule", never "a buy". Education and tooling, not financial advice.
- Academic, evidence-based tone; cite sources; state data time and that Yahoo data is delayed.
'@
Set-Content -Path (Join-Path $Project "CLAUDE.md") -Value $Claude -Encoding UTF8
New-Item -ItemType Directory -Force -Path (Join-Path $Project "trader\kw") | Out-Null
Copy-Item -Force (Join-Path $Kw "config.example.json") (Join-Path $Project "trader\kw\config.json")

# 5. Check Python
$Py = Get-Command python -ErrorAction SilentlyContinue
if (-not $Py) { $Py = Get-Command py -ErrorAction SilentlyContinue }
if ($Py) { & $Py.Source --version } else { Write-Warning "Python not found: install Python 3.8+ from python.org" }

Write-Host ""
Write-Host "Done. Project: $Project"
Write-Host "Open it:  cd `"$Project`"; claude"
