using System;
using System.Diagnostics;
using System.IO;
using System.Net.Sockets;
using System.Threading;
using System.Windows.Forms;

public class Host3Iniciar
{
    private const int Porta = 8503;
    private static string Pasta;
    private static string Log;

    [STAThread]
    public static void Main()
    {
        Pasta = AppDomain.CurrentDomain.BaseDirectory;
        Log = Path.Combine(Pasta, "Host3_inicializacao.log");
        string url = "http://localhost:8503";
        string arquivo = Path.Combine(Pasta, "Host3_IA_Central_Reuniao.py");

        if (!File.Exists(arquivo))
        {
            Avisar("Não encontrei Host3_IA_Central_Reuniao.py. Deixe o executável dentro da pasta do Host 3.");
            return;
        }

        if (PortaEstaAberta())
        {
            AbrirNavegador(url);
            return;
        }

        try
        {
            ProcessStartInfo inicio = new ProcessStartInfo();
            inicio.FileName = "python";
            inicio.Arguments = "-m streamlit run \"Host3_IA_Central_Reuniao.py\" --server.port 8503 --server.headless true";
            inicio.WorkingDirectory = Pasta;
            inicio.UseShellExecute = false;
            inicio.CreateNoWindow = true;
            Process servidor = Process.Start(inicio);

            if (servidor == null)
            {
                Avisar("Não foi possível iniciar o Python. Confira se Python e Streamlit estão instalados.");
                return;
            }

            File.AppendAllText(Log, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " - Host 3 iniciado. PID=" + servidor.Id + Environment.NewLine);

            for (int i = 0; i < 90; i++)
            {
                if (PortaEstaAberta())
                {
                    AbrirNavegador(url);
                    return;
                }
                if (servidor.HasExited)
                {
                    Avisar("O Host 3 encerrou durante a inicialização. Confira Python, Streamlit e Ollama. Consulte Host3_inicializacao.log.");
                    return;
                }
                Thread.Sleep(1000);
            }

            Avisar("O Host 3 demorou para responder. Aguarde um pouco e tente abrir novamente. Se continuar, confira Host3_inicializacao.log.");
        }
        catch (Exception ex)
        {
            try { File.AppendAllText(Log, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " - ERRO: " + ex.ToString() + Environment.NewLine); } catch { }
            Avisar("Não foi possível iniciar o Host 3. Confira se o Python está instalado e disponível no PATH. Detalhes em Host3_inicializacao.log.");
        }
    }

    private static bool PortaEstaAberta()
    {
        try
        {
            using (TcpClient cliente = new TcpClient())
            {
                IAsyncResult resultado = cliente.BeginConnect("127.0.0.1", Porta, null, null);
                bool conectou = resultado.AsyncWaitHandle.WaitOne(250);
                if (!conectou) return false;
                cliente.EndConnect(resultado);
                return true;
            }
        }
        catch { return false; }
    }

    private static void AbrirNavegador(string url)
    {
        try
        {
            ProcessStartInfo navegador = new ProcessStartInfo(url);
            navegador.UseShellExecute = true;
            Process.Start(navegador);
        }
        catch
        {
            Avisar("O Host 3 está iniciado. Abra manualmente: " + url);
        }
    }

    private static void Avisar(string mensagem)
    {
        MessageBox.Show(mensagem, "Plataforma Bitcoin Quântica - Host 3", MessageBoxButtons.OK, MessageBoxIcon.Information);
    }
}
