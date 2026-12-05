$ErrorActionPreference = 'Stop'
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = Join-Path $base 'Host3_Iniciar.cs'
$output = Join-Path $base 'Host3_Iniciar.exe'
if (-not (Test-Path $source)) { throw 'Arquivo Host3_Iniciar.cs não encontrado.' }
try {
    Add-Type -TypeDefinition (Get-Content -LiteralPath $source -Raw) -Language CSharp -OutputAssembly $output -OutputType WindowsApplication -ReferencedAssemblies @('System.dll', 'System.Windows.Forms.dll')
    Write-Host 'Executável criado:' $output -ForegroundColor Green
    Write-Host 'Agora abra Host3_Iniciar.exe com dois cliques.'
} catch {
    Write-Host 'Não foi possível criar o executável automaticamente.' -ForegroundColor Red
    Write-Host $_
    exit 1
}
