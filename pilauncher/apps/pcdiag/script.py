"""Script PowerShell della Diagnostica PC e comando che lo avvia.

Il gadget scrive diag.ps1 nella sua chiavetta (etichetta LABEL) e lo avvia digitando COMMAND nella finestra Esegui.
Tutti i comandi sono SOLO DI LETTURA: niente riparazioni (sfc, DISM, chkdsk), niente modifiche alle impostazioni.
Senza privilegi di amministratore alcuni comandi rispondono "accesso negato": l'errore finisce nel log e si va avanti.

Ogni passo gira in un job con timeout, così un comando bloccato (es. nltest fuori dominio) non ferma il resto.
Dopo ogni passo lo script preme Bloc Scorr: il gadget vede cambiare la spia e conta i passi finiti.
Alla fine Bloc Scorr torna com'era e la chiavetta viene espulsa (il gadget lo vede e legge il log).
"""

LABEL = "PIDIAG"
SCRIPT_NAME = "diag.ps1"

# Comando per la finestra Esegui (max 259 caratteri). Niente parentesi graffe, chiocciole o altri tasti AltGr:
# si digita uguale su layout italiano e americano. -EP Bypass serve ai moduli (Storage, NetTCPIP...) quando i
# criteri di esecuzione sono "Restricted"; lo script stesso è letto con gc e passato a iex.
COMMAND = ('powershell -NoP -NoExit -EP Bypass -C "$d=(gcim Win32_LogicalDisk -Filter \\"VolumeName=\'%s\'\\").DeviceID;'
           'iex(gc -Raw $d\\%s)"' % (LABEL, SCRIPT_NAME))

# (titolo, codice PowerShell, timeout in secondi). Nel codice: $D = radice della chiavetta (es. E:), $TAG = nome
# del log senza estensione.
STEPS = [
    ("Riepilogo PC e utente", r"""
$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$adm = (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$pend = @()
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') { $pend += 'aggiornamenti componenti' }
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') { $pend += 'Windows Update' }
if ((Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager' -EA SilentlyContinue).PendingFileRenameOperations) { $pend += 'file da sostituire' }
[pscustomobject][ordered]@{
  'Nome PC' = $env:COMPUTERNAME
  'Dominio' = $cs.Domain
  'Nel dominio' = $cs.PartOfDomain
  'Utente' = $id.Name
  'Amministratore' = $adm
  'Windows' = "$($os.Caption) $($os.Version)"
  'Installato il' = $os.InstallDate
  'Ultimo avvio' = $os.LastBootUpTime
  'Acceso da' = '{0:N1} giorni' -f ((Get-Date) - $os.LastBootUpTime).TotalDays
  'Memoria' = '{0:N1} GB liberi su {1:N1} GB' -f ($os.FreePhysicalMemory / 1MB), ($os.TotalVisibleMemorySize / 1MB)
  'Riavvio in sospeso' = $(if ($pend) { 'SI: ' + ($pend -join ', ') } else { 'no' })
} | Format-List
""", 60),
    ("Sistema (systeminfo)", "systeminfo", 120),
    ("Computer e Windows (Get-ComputerInfo)", r"""
Get-ComputerInfo | Select-Object WindowsProductName, WindowsEditionId, OsDisplayVersion, WindowsVersion, OsBuildNumber,
  OsArchitecture, OsLanguage, OsInstallDate, OsLastBootUpTime, OsUptime, CsManufacturer, CsModel, CsSystemFamily,
  CsSystemSKUNumber, CsDomain, CsPartOfDomain, CsDomainRole, CsUserName, CsNumberOfLogicalProcessors,
  CsTotalPhysicalMemory, CsProcessors, BiosManufacturer, BiosSMBIOSBIOSVersion, BiosReleaseDate, BiosSeralNumber,
  BiosFirmwareType, TimeZone, LogonServer, PowerPlatformRole, DeviceGuardSmartStatus | Format-List
""", 180),
    ("BIOS e numero di serie", r"""
Get-CimInstance Win32_BIOS | Format-List Manufacturer, SMBIOSBIOSVersion, SerialNumber, ReleaseDate
Get-CimInstance Win32_ComputerSystemProduct | Format-List Vendor, Name, Version, IdentifyingNumber, UUID
Get-CimInstance Win32_BaseBoard | Format-List Manufacturer, Product, SerialNumber
Get-CimInstance Win32_Processor | Format-List Name, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed
""", 60),
    ("BitLocker", r"""
manage-bde -status
''
'Stato visto da Esplora risorse (funziona anche senza amministratore):'
$m = @{0 = 'non crittografato/non applicabile'; 1 = 'ATTIVO'; 2 = 'disattivato'; 3 = 'crittografia in corso';
       4 = 'decrittografia in corso'; 5 = 'SOSPESO'; 6 = 'attivo (unita bloccata)'; 8 = 'in attesa di attivazione'}
(New-Object -ComObject Shell.Application).NameSpace(17).Items() | ForEach-Object {
  $v = $_.ExtendedProperty('System.Volume.BitLockerProtection')
  if ($null -ne $v) { '  {0,-32} {1}' -f $_.Name, $(if ($m.ContainsKey([int]$v)) { $m[[int]$v] } else { $v }) }
}
""", 60),
    ("Dischi e spazio libero", r"""
Get-PhysicalDisk | Sort-Object DeviceId | Format-Table -AutoSize DeviceId, FriendlyName, MediaType, BusType,
  HealthStatus, OperationalStatus, @{n = 'GB'; e = { [math]::Round($_.Size / 1GB) } }
Get-CimInstance Win32_DiskDrive | Format-Table -AutoSize Index, Model, Status, InterfaceType, @{n = 'GB'; e = { [math]::Round($_.Size / 1GB) } }
Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Format-Table -AutoSize DeviceID, VolumeName, FileSystem,
  @{n = 'GB'; e = { [math]::Round($_.Size / 1GB, 1) } }, @{n = 'Liberi GB'; e = { [math]::Round($_.FreeSpace / 1GB, 1) } },
  @{n = 'Liberi %'; e = { if ($_.Size) { [math]::Round(100 * $_.FreeSpace / $_.Size) } } }
""", 90),
    ("Memoria e processi", r"""
'Processi che usano piu memoria:'
Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 15 | Format-Table -AutoSize Name, Id,
  @{n = 'MB'; e = { [math]::Round($_.WorkingSet64 / 1MB) } }, @{n = 'CPU s'; e = { [math]::Round($_.CPU) } }
'Processi con piu tempo di CPU:'
Get-Process | Sort-Object CPU -Descending | Select-Object -First 10 | Format-Table -AutoSize Name, Id,
  @{n = 'CPU s'; e = { [math]::Round($_.CPU) } }, @{n = 'MB'; e = { [math]::Round($_.WorkingSet64 / 1MB) } }
""", 60),
    ("Rete (ipconfig /all)", "ipconfig /all", 60),
    ("Schede e profili di rete", r"""
Get-NetAdapter | Sort-Object Name | Format-Table -AutoSize Name, InterfaceDescription, Status, LinkSpeed, MacAddress
Get-NetConnectionProfile | Format-Table -AutoSize InterfaceAlias, Name, NetworkCategory, IPv4Connectivity
""", 60),
    ("Wi-Fi (netsh wlan)", "netsh wlan show interfaces", 60),
    ("Tabella di routing", "route print", 60),
    ("Proxy", r"""
netsh winhttp show proxy
'Impostazioni Internet dell utente:'
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' |
  Format-List ProxyEnable, ProxyServer, ProxyOverride, AutoConfigURL, AutoDetect
""", 60),
    ("Connettivita (gateway, Internet, HTTPS)", r"""
$gw = (Get-NetRoute -DestinationPrefix 0.0.0.0/0 -EA SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 1).NextHop
if ($gw) { "Ping del gateway $gw"; Test-Connection $gw -Count 4 -EA Continue | Format-Table -AutoSize Address, ResponseTime, StatusCode }
else { 'Nessun gateway predefinito' }
Test-NetConnection | Format-List ComputerName, RemoteAddress, InterfaceAlias, SourceAddress, PingSucceeded, PingReplyDetails
Test-NetConnection www.microsoft.com -Port 443 | Format-List ComputerName, RemoteAddress, RemotePort, TcpTestSucceeded
""", 120),
    ("DNS (nslookup)", r"""
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object ServerAddresses | Format-Table -AutoSize InterfaceAlias, ServerAddresses
nslookup www.microsoft.com
if ($env:USERDNSDOMAIN) {
  nslookup $env:USERDNSDOMAIN
  nslookup -type=SRV "_ldap._tcp.dc._msdcs.$($env:USERDNSDOMAIN)"
} else { 'Utente non di dominio (USERDNSDOMAIN vuoto)' }
""", 90),
    ("Dominio e Entra ID (nltest, dsregcmd)", r"""
"Server di accesso: $env:LOGONSERVER"
nltest "/dsgetdc:$env:USERDNSDOMAIN"
nltest "/sc_query:$env:USERDNSDOMAIN"
dsregcmd /status
""", 90),
    ("Criteri di gruppo (gpresult /r)", "gpresult /r", 180),
    ("Aggiornamenti installati", r"""
Get-HotFix | Sort-Object { $_.InstalledOn -as [datetime] } -Descending | Select-Object -First 25 |
  Format-Table -AutoSize HotFixID, Description, InstalledOn, InstalledBy
""", 90),
    ("Eventi critici ed errori recenti", r"""
function Short($e) { $t = (($e.Message -split "`r?`n")[0]); if ($t.Length -gt 160) { $t.Substring(0, 160) } else { $t } }
$since = (Get-Date).AddDays(-7)
foreach ($ln in 'System', 'Application') {
  "--- Registro $ln, ultimi 7 giorni (critici ed errori, max 40) ---"
  Get-WinEvent -FilterHashtable @{LogName = $ln; Level = 1, 2; StartTime = $since} -MaxEvents 40 -EA SilentlyContinue |
    Format-Table -AutoSize -Wrap TimeCreated, Id, LevelDisplayName, ProviderName, @{n = 'Messaggio'; e = { Short $_ } }
}
'--- Spegnimenti imprevisti e schermate blu, ultimi 30 giorni ---'
Get-WinEvent -FilterHashtable @{LogName = 'System'; Id = 41, 6008, 1001; StartTime = (Get-Date).AddDays(-30)} -MaxEvents 20 -EA SilentlyContinue |
  Format-Table -AutoSize -Wrap TimeCreated, Id, ProviderName, @{n = 'Messaggio'; e = { Short $_ } }
""", 120),
    ("Periferiche con problemi", r"""
$bad = Get-PnpDevice -PresentOnly -EA SilentlyContinue | Where-Object Status -ne 'OK'
if ($bad) { $bad | Sort-Object Class | Format-Table -AutoSize Status, Class, FriendlyName, InstanceId } else { 'Nessuna periferica in errore' }
""", 60),
    ("Servizi automatici non avviati", r"""
Get-CimInstance Win32_Service -Filter "StartMode='Auto' AND State<>'Running'" | Sort-Object Name |
  Format-Table -AutoSize Name, DisplayName, State, ExitCode
""", 60),
    ("Antivirus e firewall", r"""
Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct -EA Continue |
  Format-Table -AutoSize displayName, productState, timestamp
Get-MpComputerStatus -EA Continue | Format-List AMServiceEnabled, AntivirusEnabled, RealTimeProtectionEnabled,
  AntivirusSignatureLastUpdated, QuickScanEndTime, FullScanEndTime
Get-NetFirewallProfile -EA Continue | Format-Table -AutoSize Name, Enabled, DefaultInboundAction
""", 60),
    ("Stampanti", r"""
Get-Printer | Sort-Object Name | Format-Table -AutoSize Name, DriverName, PortName, PrinterStatus, Shared
"Predefinita: $((Get-CimInstance Win32_Printer | Where-Object Default).Name)"
""", 60),
    ("Ora e sincronizzazione", r"""
"Ora del PC: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')"
Get-TimeZone | Format-List Id, DisplayName
w32tm /query /status
w32tm /query /source
""", 60),
    ("Batteria", r"""
$b = Get-CimInstance Win32_Battery
if (-not $b) { 'Nessuna batteria (PC fisso?)'; return }
$b | Format-List Name, EstimatedChargeRemaining, EstimatedRunTime, BatteryStatus
$full = (Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity -EA SilentlyContinue | Select-Object -First 1).FullChargedCapacity
$design = (Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData -EA SilentlyContinue | Select-Object -First 1).DesignedCapacity
if ($full -and $design) { 'Capacita: {0} mWh su {1} di progetto ({2:N0}%)' -f $full, $design, (100 * $full / $design) }
powercfg /batteryreport /output "$D\$($TAG)_batteria.html"
""", 90),
]

_HEAD = r"""# Diagnostica PC - PiLauncher {version}
# SOLO LETTURA: questo script raccoglie informazioni e non modifica nulla sul PC.
# Avvio manuale: tasto destro > Esegui con PowerShell, oppure:  powershell -EP Bypass -File E:\diag.ps1
$ErrorActionPreference = 'Continue'
if (-not $d) {{ $d = Split-Path -Qualifier $PSCommandPath }}
$d = $d.TrimEnd('\')
$tag = '{{0}}_{{1}}' -f $env:COMPUTERNAME, (Get-Date -Format 'yyyy-MM-dd_HHmm')
$log = "$d\$tag.txt"
$N = {n}
$i = 0
try {{ $ws = New-Object -ComObject WScript.Shell }} catch {{ $ws = $null }}
try {{ $Host.UI.RawUI.WindowTitle = 'Diagnostica PC - solo lettura' }} catch {{ }}

function Say($t, $c = 'Gray') {{ Write-Host $t -ForegroundColor $c }}
function Out($t) {{ Add-Content -LiteralPath $log -Value $t -Encoding UTF8 }}
function Tick {{ if ($ws) {{ try {{ $ws.SendKeys('{{SCROLLLOCK}}') }} catch {{ }} }} }}

function Step([string]$name, [string]$code, [int]$timeout) {{
  $script:i++
  Say ('[{{0}}/{{1}}] {{2}}' -f $script:i, $N, $name) 'Cyan'
  Out ''
  Out ('=' * 78)
  Out ('[{{0}}/{{1}}] {{2}}' -f $script:i, $N, $name)
  Out ('=' * 78)
  $t0 = Get-Date
  $pre = "`$D = `$args[0]; `$TAG = `$args[1]; "
  $run = "& {{`n$code`n}} 2>&1 | Out-String -Width 220"
  $res = $null
  try {{
    $sb = [scriptblock]::Create("try {{ Set-ExecutionPolicy -Scope Process Bypass -Force -EA Stop }} catch {{ }}; $pre$run")
    $j = Start-Job -ScriptBlock $sb -ArgumentList $d, $tag
    if (Wait-Job $j -Timeout $timeout) {{ $res = Receive-Job $j 2>&1 | Out-String -Width 220 }}
    else {{ Stop-Job $j; $res = "!! TIMEOUT: nessuna risposta in $timeout s, passo interrotto" }}
    Remove-Job $j -Force
  }} catch {{
    # job non disponibili (criteri aziendali): esecuzione diretta, senza timeout
    try {{ $res = & ([scriptblock]::Create("$pre$run")) $d $tag }} catch {{ $res = "!! ERRORE: $_" }}
  }}
  Out ("$res".TrimEnd())
  Out ('({{0:N1}} s)' -f ((Get-Date) - $t0).TotalSeconds)
  Tick
}}

Say 'Diagnostica PC del gadget PiLauncher - SOLO LETTURA, non modifica nulla.' 'Green'
Say "Log: $log"
Say 'Non usare il PC finche non compare "Fatto" (servono alcuni minuti).' 'Yellow'
Out "Diagnostica PC - PiLauncher {version}"
Out ("PC: {{0}}   Utente: {{1}}\{{2}}   Data: {{3}}" -f $env:COMPUTERNAME, $env:USERDOMAIN, $env:USERNAME, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
try {{ $adm = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) }} catch {{ $adm = '?' }}
Out ("PowerShell {{0}}   Amministratore: {{1}}   Solo lettura: nessuna riparazione eseguita" -f $PSVersionTable.PSVersion, $adm)
if ($adm -ne $true) {{ Out 'Senza privilegi di amministratore alcuni comandi rispondono "accesso negato": e normale.' }}
"""

_TAIL = r"""
Out ''
Out ("Fine: {0}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
if ($i % 2) { Tick }   # Bloc Scorr torna com'era
Say "Log salvato sul gadget: $log" 'Green'
Set-Location $env:USERPROFILE
[GC]::Collect()
Start-Sleep -Seconds 2
Say 'Espello la chiavetta del gadget...'
try { (New-Object -ComObject Shell.Application).Namespace(17).ParseName("$d\").InvokeVerb('Eject') } catch { }
Say 'Fatto. Puoi chiudere questa finestra e staccare il gadget.' 'Green'
"""


def build(version="?"):
    """Testo completo di diag.ps1 (UTF-8 con BOM: Windows PowerShell 5.1 legge bene gli accenti solo così)."""
    parts = [_HEAD.format(version=version, n=len(STEPS))]
    for title, code, timeout in STEPS:
        assert "\n'@" not in code
        parts.append("Step '%s' @'\n%s\n'@ %d\n" % (title.replace("'", "''"), code.strip("\n"), timeout))
    parts.append(_TAIL)
    return "\ufeff" + "".join(parts).replace("\r\n", "\n").replace("\n", "\r\n")
