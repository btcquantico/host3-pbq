$ErrorActionPreference = 'Stop'
$Pasta = Split-Path -Parent $MyInvocation.MyCommand.Path
$Url = 'http://localhost:8503'
$Log = Join-Path $Pasta 'Host3_execucao.log'
$Erro = Join-Path $Pasta 'Host3_erros.log'

function Testar-Porta {
    $cliente = New-Object System.Net.Sockets.TcpClient
    try {
        $resultado = $cliente.BeginConnect('127.0.0.1', 8503, $null, $null)
        if (-not $resultado.AsyncWaitHandle.WaitOne(300)) { return $false }
        $cliente.EndConnect($resultado)
        return $true
    } catch { return $false }
    finally { $cliente.Close() }
}

function Mostrar-Erro([string]$Mensagem) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($Mensagem, 'Plataforma Bitcoin Quântica - Host 3', 'OK', 'Error') | Out-Null
}

try {
    $Arquivo = Join-Path $Pasta 'Host3_IA_Central_Reuniao.py'
    if (-not (Test-Path -LiteralPath $Arquivo)) {
        throw 'Não encontrei Host3_IA_Central_Reuniao.py. Mantenha o iniciador dentro da pasta do Host 3.'
    }

    if (-not (Testar-Porta)) {
        $Python = Get-Command python -ErrorAction SilentlyContinue
        if (-not $Python) { throw 'Python não foi encontrado. Instale o Python e marque a opção Add Python to PATH.' }

        $Argumentos = '-m streamlit run "Host3_IA_Central_Reuniao.py" --server.port 8503 --server.headless true'
        $Processo = Start-Process -FilePath $Python.Source -ArgumentList $Argumentos -WorkingDirectory $Pasta -WindowStyle Hidden -PassThru -RedirectStandardOutput $Log -RedirectStandardError $Erro
        Add-Content -LiteralPath $Log -Value ("`r`n[{0}] Inicializador acionado. PID={1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Processo.Id)

        $Pronto = $false
        for ($i = 0; $i -lt 90; $i++) {
            Start-Sleep -Seconds 1
            if (Testar-Porta) { $Pronto = $true; break }
            if ($Processo.HasExited) { break }
        }
        if (-not $Pronto) {
            $Detalhe = ''
            if (Test-Path -LiteralPath $Erro) { $Detalhe = Get-Content -LiteralPath $Erro -Tail 12 | Out-String }
            if (-not $Detalhe) { $Detalhe = 'Confira se o Streamlit está instalado: python -m pip install streamlit' }
            throw "O Host 3 não iniciou corretamente.`r`n`r`n$Detalhe`r`nConsulte Host3_erros.log e Host3_execucao.log na pasta."
        }
    }

    Start-Process $Url
    Add-Content -LiteralPath $Log -Value ("[{0}] Navegador aberto em {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Url)
} catch {
    try { Add-Content -LiteralPath $Erro -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $_.Exception.Message) } catch {}
    Mostrar-Erro $_.Exception.Message
}
