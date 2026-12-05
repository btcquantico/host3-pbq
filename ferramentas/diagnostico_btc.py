# -*- coding: utf-8 -*-
"""
Diagnóstico SOMENTE LEITURA do BTC na Binance (par BTC/USDT) para o Host 3 / PBQ.

- NÃO envia ordens, NÃO saca, NÃO altera o Host 3 e NÃO grava suas chaves.
- Use de preferência uma API Key com permissão apenas de LEITURA.
- Gera um relatório de texto na mesma pasta (sem chaves) para você me enviar.

Como rodar (num terminal novo, na pasta do Host 3):
    python diagnostico_btc.py
"""
import sys
import getpass
from datetime import datetime

try:
    import ccxt
except ImportError:
    print("ccxt não encontrado. Rode: python -m pip install ccxt")
    sys.exit(1)

ATIVO = "BTC/USDT"
SAT = 1e-8
DIA_MS = 86_400_000
LINHAS = []


def p(txt=""):
    print(txt)
    LINHAS.append(str(txt))


def fmt_ts(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "?"


def sats(x):
    return f"{x / SAT:+.0f} sat"


def criar_exchange(api_key, api_secret):
    return ccxt.binance({
        "apiKey": api_key.strip(),
        "secret": api_secret.strip(),
        "enableRateLimit": True,
        "timeout": 15000,
        "options": {
            "defaultType": "spot",
            "adjustForTimeDifference": True,
            "recvWindow": 60000,
        },
    })


def paginar(buscar, since_ms, limite=1000):
    """Busca páginas por 'since' sem repetir itens (por id)."""
    saida, vistos, cursor = [], set(), since_ms
    while True:
        lote = buscar(cursor, limite) or []
        novos = [x for x in lote if str(x.get("id")) not in vistos]
        if not novos:
            break
        for x in novos:
            vistos.add(str(x.get("id")))
        saida.extend(novos)
        if len(lote) < limite:
            break
        cursor = max(int(x.get("timestamp") or 0) for x in lote) + 1
    return saida


def taxas_do_trade(t):
    """Retorna (taxa_btc, taxa_usdt, outras{moeda: valor})."""
    fees = t.get("fees") or []
    if t.get("fee") and not fees:
        fees = [t["fee"]]
    info = t.get("info") or {}
    if not fees and info.get("commission") is not None:
        fees = [{"cost": info.get("commission"), "currency": info.get("commissionAsset")}]
    btc = usdt = 0.0
    outras = {}
    for f in fees:
        try:
            v = float(f.get("cost") or 0)
        except Exception:
            continue
        moeda = str(f.get("currency") or "").upper()
        if moeda == "BTC":
            btc += v
        elif moeda == "USDT":
            usdt += v
        elif moeda:
            outras[moeda] = outras.get(moeda, 0.0) + v
    return btc, usdt, outras


def janelas(inicio_ms, fim_ms, dias=89):
    passo = dias * DIA_MS
    ini = inicio_ms
    while ini < fim_ms:
        fim = min(ini + passo, fim_ms)
        yield ini, fim
        ini = fim + 1


def secao_saldos(ex):
    p("=" * 70)
    p("1) SALDOS DE BTC NA BINANCE")
    p("=" * 70)
    total_spot = 0.0
    try:
        bal = ex.fetch_balance()
        b = bal.get("BTC") or {}
        livre = float(b.get("free") or 0)
        usado = float(b.get("used") or 0)
        total_spot = float(b.get("total") or 0)
        p(f"Spot: livre {livre:.8f} | em ordens abertas {usado:.8f} | total {total_spot:.8f} BTC")
    except Exception as e:
        p(f"Não consegui ler o saldo Spot: {type(e).__name__}: {e}")
    try:
        fb = ex.fetch_balance({"type": "funding"})
        f = fb.get("BTC") or {}
        p(f"Funding (carteira de financiamento): total {float(f.get('total') or 0):.8f} BTC")
    except Exception as e:
        p(f"Funding: não consegui ler ({type(e).__name__}). Pode faltar permissão; confira no app.")
    p("Obs.: saldo em Earn/Poupança, Convert ou margem NÃO aparece aqui; confira no app.")
    return total_spot


def secao_trades(ex, since_ms):
    p("")
    p("=" * 70)
    p(f"2) TRADES {ATIVO} (desde {fmt_ts(since_ms)})")
    p("=" * 70)
    trades = paginar(lambda s, l: ex.fetch_my_trades(ATIVO, s, l), since_ms)
    clientes = {}
    try:
        ordens = paginar(lambda s, l: ex.fetch_orders(ATIVO, s, l), since_ms)
        for o in ordens:
            info = o.get("info") or {}
            cid = str(o.get("clientOrderId") or info.get("clientOrderId") or info.get("origClientOrderId") or "")
            clientes[str(o.get("id"))] = cid
    except Exception as e:
        p(f"Aviso: não consegui ler as ordens para identificar PBQ ({type(e).__name__}: {e})")

    trades.sort(key=lambda x: int(x.get("timestamp") or 0))
    linhas = []
    for t in trades:
        oid = str(t.get("order") or (t.get("info") or {}).get("orderId") or "")
        cid = clientes.get(oid, "")
        classe = "PBQ" if cid.startswith("PBQ_") else ("EXTERNO" if cid else "SEM_ID")
        qtd = float(t.get("amount") or 0)
        preco = float(t.get("price") or 0)
        custo = float(t.get("cost") or qtd * preco)
        fb, fu, fo = taxas_do_trade(t)
        lado = str(t.get("side") or "").lower()
        efeito = (qtd - fb) if lado == "buy" else -(qtd + fb)
        linhas.append(dict(ts=int(t.get("timestamp") or 0), lado=lado, qtd=qtd, preco=preco,
                           custo=custo, fb=fb, fu=fu, fo=fo, oid=oid, cid=cid,
                           classe=classe, efeito=efeito))

    p(f"{len(linhas)} trade(s) encontrados.")
    p("")
    p("data/hora          lado  qtd BTC       preço       taxa BTC     taxa USDT  outras taxas      classe    ordem")
    for r in linhas:
        outras = ",".join(f"{k}:{v:.6f}" for k, v in r["fo"].items()) or "-"
        p(f"{fmt_ts(r['ts'])}  {r['lado']:<4}  {r['qtd']:.8f}  {r['preco']:>10.2f}  "
          f"{r['fb']:.8f}  {r['fu']:>9.6f}  {outras:<16}  {r['classe']:<8}  {r['oid']}")

    p("")
    p("--- Totais por classe (efeito líquido em BTC, já descontando taxas em BTC) ---")
    totais = {}
    for r in linhas:
        totais[r["classe"]] = totais.get(r["classe"], 0.0) + r["efeito"]
    for k, v in sorted(totais.items()):
        p(f"{k:<8}: {v:.8f} BTC")
    p(f"TOTAL   : {sum(totais.values()):.8f} BTC")

    alertas = []
    if any(r["fo"] for r in linhas):
        alertas.append("Há trades com taxa paga em outra moeda (ex.: BNB). O Host só desconta taxa em BTC/USDT.")
    if any(r["classe"] == "SEM_ID" for r in linhas):
        alertas.append("Há trades sem clientOrderId identificável (não dá para provar se são PBQ).")
    if any(r["classe"] == "EXTERNO" and r["lado"] == "sell" for r in linhas):
        alertas.append("Há VENDAS externas (não PBQ) no período; elas consomem o saldo da carteira.")
    if alertas:
        p("")
        p("ALERTAS:")
        for a in alertas:
            p(f" - {a}")
    return linhas, totais


def secao_movimentos(ex, since_ms):
    p("")
    p("=" * 70)
    p("3) DEPÓSITOS E SAQUES DE BTC")
    p("=" * 70)
    agora = int(ex.milliseconds())
    dep_total = saq_total = saq_taxas = 0.0

    p("Depósitos:")
    try:
        vistos = set()
        for ini, fim in janelas(since_ms, agora):
            for d in ex.fetch_deposits("BTC", ini, 1000, {"endTime": fim}) or []:
                chave = str(d.get("txid") or d.get("id"))
                if chave in vistos:
                    continue
                vistos.add(chave)
                ok = str(d.get("status") or "").lower() == "ok"
                v = float(d.get("amount") or 0)
                p(f"  {fmt_ts(d.get('timestamp'))}  {v:.8f} BTC  status={d.get('status')}")
                if ok:
                    dep_total += v
        if not vistos:
            p("  (nenhum)")
    except Exception as e:
        p(f"  Não consegui ler depósitos: {type(e).__name__}: {e}")

    p("Saques:")
    try:
        vistos = set()
        for ini, fim in janelas(since_ms, agora):
            for s in ex.fetch_withdrawals("BTC", ini, 1000, {"endTime": fim}) or []:
                chave = str(s.get("txid") or s.get("id"))
                if chave in vistos:
                    continue
                vistos.add(chave)
                v = float(s.get("amount") or 0)
                taxa = float((s.get("fee") or {}).get("cost") or 0)
                st = str(s.get("status") or "").lower()
                p(f"  {fmt_ts(s.get('timestamp'))}  {v:.8f} BTC  taxa {taxa:.8f}  status={s.get('status')}")
                if st == "ok":
                    saq_total += v
                    saq_taxas += taxa
        if not vistos:
            p("  (nenhum)")
    except Exception as e:
        p(f"  Não consegui ler saques: {type(e).__name__}: {e}")

    p(f"Total depositado: {dep_total:.8f} | total sacado: {saq_total:.8f} | taxas de saque: {saq_taxas:.8f}")
    p("(A Binance pode descontar a taxa de saque junto ou além do valor sacado; veja os dois cenários abaixo.)")
    return dep_total, saq_total, saq_taxas


def secao_conciliacao(total_spot, totais, mov, lotes_host, dias):
    dep, saq, taxas = mov
    net_trades = sum(totais.values())
    p("")
    p("=" * 70)
    p("4) CONCILIAÇÃO")
    p("=" * 70)
    esperado_a = net_trades + dep - saq
    esperado_b = net_trades + dep - saq - taxas
    p(f"Janela analisada: {dias} dia(s). Só é conclusivo se cobrir TODO o histórico da conta;")
    p("caso contrário a diferença inclui o saldo que você já tinha antes da janela.")
    p(f"Saldo Spot real (total)                 : {total_spot:.8f} BTC")
    p(f"Esperado (trades + depósitos - saques)  : {esperado_a:.8f} BTC  -> diferença {sats(total_spot - esperado_a)}")
    p(f"Esperado (idem, taxa de saque além)     : {esperado_b:.8f} BTC  -> diferença {sats(total_spot - esperado_b)}")
    if lotes_host is not None:
        pbq = totais.get("PBQ", 0.0)
        p("")
        p(f"Lotes PBQ no Host                       : {lotes_host:.8f} BTC")
        p(f"PBQ reconstruído só pelos trades        : {pbq:.8f} BTC  -> diferença {sats(pbq - lotes_host)}")
        p(f"BTC livre vs lotes PBQ do Host          : {sats(total_spot - lotes_host)} (negativo = reserva não coberta)")


def limpar(txt):
    """Mantém só letras e números (chaves da Binance são alfanuméricas)."""
    return "".join(c for c in str(txt) if c.isalnum() and c.isascii())


MODO_VISIVEL = False


def ler_segredo(rotulo):
    if MODO_VISIVEL:
        return input(f"{rotulo}: ")
    try:
        return getpass.getpass(f"{rotulo}: ")
    except Exception:
        return input(f"{rotulo} (pode aparecer na tela): ")


def pedir(rotulo, tentativas=6):
    """Pergunta até vir algo com cara de chave. Se o console não aceitar colar
    no campo oculto (Ctrl+V vira 1 caractere), muda sozinho para o modo visível."""
    global MODO_VISIVEL
    for _ in range(tentativas):
        v = ler_segredo(rotulo)
        if len(limpar(v)) >= 20:
            return v
        if not MODO_VISIVEL:
            MODO_VISIVEL = True
            print("  O console não aceitou colar no campo oculto (ou veio vazio).")
            print("  Vou usar o modo VISÍVEL: a chave vai aparecer na tela ao colar.")
            print("  Use uma chave só de leitura e apague-a na Binance depois, se preferir.")
        else:
            print("  (veio vazio ou curto demais; cole a chave completa e tecle Enter)")
    return ""


def ler_chaves():
    import os
    env_k = limpar(os.environ.get("BINANCE_API_KEY", ""))
    env_s = limpar(os.environ.get("BINANCE_API_SECRET", ""))
    if env_k and env_s:
        print("Usando BINANCE_API_KEY e BINANCE_API_SECRET do ambiente desta janela.")
        api_key, api_secret = env_k, env_s
    else:
        print("São DOIS campos da Binance: a API Key (chave) e o Secret (chave secreta).")
        print("Cole um de cada vez e tecle Enter. Se nada aparecer ao colar, é normal.")
        print()
        bruto_key = pedir("1/2 - Cole a API KEY e tecle Enter")
        partes = bruto_key.split()
        if len(partes) >= 2:
            api_key, api_secret = limpar(partes[0]), limpar(partes[1])
            print("Detectei as duas chaves coladas juntas; usei a primeira como Key e a segunda como Secret.")
        else:
            api_key = limpar(bruto_key)
            api_secret = limpar(pedir("2/2 - Cole o API SECRET e tecle Enter"))
    print()
    print(f"Conferência (sem expor): Key com {len(api_key)} caracteres"
          + (f", começa com '{api_key[:4]}' e termina com '{api_key[-4:]}'" if len(api_key) >= 8 else "")
          + f"; Secret com {len(api_secret)} caracteres.")
    if len(api_key) != 64 or len(api_secret) != 64:
        print("ATENÇÃO: chaves da Binance costumam ter 64 caracteres cada. Se não for o caso,")
        print("a chave foi colada incompleta ou o campo errado. Se o Secret foi perdido, crie outra chave.")
    return api_key, api_secret


def testar_acesso(ex):
    """Falha cedo, com explicação, em vez de imprimir um relatório vazio."""
    try:
        ex.fetch_balance()
        return True
    except ccxt.AuthenticationError as e:
        print()
        print(f"A Binance recusou a chave: {e}")
        print("O que conferir:")
        print(" 1) Key e Secret não estão trocados (a Key é a primeira, o Secret é a segunda).")
        print(" 2) Cada um foi copiado COMPLETO, 64 caracteres, sem espaço no começo/fim.")
        print(" 3) A chave existe e está ativa em binance.com > Gerenciamento de API (não foi apagada).")
        print(" 4) Ela é da Binance internacional (não Binance.US nem testnet).")
        print(" 5) Tem permissão 'Ativar leitura'. Se usar restrição de IP, inclua o IP deste computador.")
        print("O Secret só aparece uma vez ao criar a chave; se perdeu, crie uma nova (só leitura).")
        return False
    except Exception as e:
        print(f"Falha ao falar com a Binance: {type(e).__name__}: {e}")
        return False


def formulario_tk():
    """Janela simples com campos para colar (Ctrl+V funciona). Retorna dict ou None."""
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception:
        return None
    root.title("Diagnóstico BTC - somente leitura")
    root.resizable(False, False)
    resultado = {}

    def campo(linha, rotulo, oculto=False, padrao=""):
        tk.Label(root, text=rotulo, anchor="w").grid(row=linha, column=0, sticky="w", padx=12, pady=(10, 0))
        e = tk.Entry(root, width=72, show="*" if oculto else "")
        e.grid(row=linha + 1, column=0, padx=12)
        if padrao:
            e.insert(0, padrao)
        return e

    e_key = campo(0, "1) API KEY (cole com Ctrl+V; aparece como ***):", True)
    e_sec = campo(2, "2) API SECRET (cole com Ctrl+V; aparece como ***):", True)
    e_dias = campo(4, "Dias de histórico:", False, "365")
    e_lotes = campo(6, "Total dos lotes PBQ no Host, em BTC (opcional):", False, "")

    def ok():
        resultado.update(key=e_key.get(), secret=e_sec.get(), dias=e_dias.get(), lotes=e_lotes.get())
        root.destroy()

    tk.Button(root, text="Rodar diagnóstico", command=ok).grid(row=8, column=0, pady=14)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    e_key.focus_set()
    try:
        root.lift()
        root.attributes("-topmost", True)
    except Exception:
        pass
    root.mainloop()
    return resultado or None


def main():
    import os
    p("Diagnóstico somente leitura - Host 3 / PBQ")
    p("Suas chaves NÃO serão gravadas em lugar nenhum.")
    print()

    dias_txt = lotes_txt = ""
    tem_env = bool(limpar(os.environ.get("BINANCE_API_KEY", "")) and limpar(os.environ.get("BINANCE_API_SECRET", "")))
    form = None if tem_env else formulario_tk()
    if form:
        api_key, api_secret = limpar(form.get("key", "")), limpar(form.get("secret", ""))
        dias_txt, lotes_txt = form.get("dias", ""), form.get("lotes", "")
        print(f"Conferência (sem expor): Key com {len(api_key)} caracteres; Secret com {len(api_secret)} caracteres.")
        if len(api_key) != 64 or len(api_secret) != 64:
            print("ATENÇÃO: chaves da Binance costumam ter 64 caracteres cada.")
    else:
        api_key, api_secret = ler_chaves()
    if not api_key or not api_secret:
        print("Chave ou secret vazios. Encerrando.")
        return

    dias_txt = (dias_txt or "").strip()
    if not dias_txt and not form:
        dias_txt = input("Quantos dias de histórico analisar? [365]: ").strip()
    dias = int(dias_txt) if dias_txt.isdigit() and int(dias_txt) > 0 else 365
    lotes_txt = (lotes_txt or "").strip().replace(",", ".")
    if not lotes_txt and not form:
        lotes_txt = input("Total dos lotes PBQ no Host em BTC (opcional, ex.: 0.00103896): ").strip().replace(",", ".")
    try:
        lotes_host = float(lotes_txt) if lotes_txt else None
    except ValueError:
        lotes_host = None

    ex = criar_exchange(api_key, api_secret)
    if not testar_acesso(ex):
        try:
            input("\nPressione Enter para fechar...")
        except Exception:
            pass
        return
    since_ms = int(ex.milliseconds()) - dias * DIA_MS
    p(f"Gerado em {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | par {ATIVO} | {dias} dia(s)")

    total_spot = secao_saldos(ex)
    try:
        _, totais = secao_trades(ex, since_ms)
    except Exception as e:
        p(f"ERRO ao ler trades: {type(e).__name__}: {e}")
        totais = {}
    mov = secao_movimentos(ex, since_ms)
    secao_conciliacao(total_spot, totais, mov, lotes_host, dias)

    nome = f"diagnostico_btc_{datetime.now().strftime('%Y-%m-%d_%H%M')}.txt"
    try:
        with open(nome, "w", encoding="utf-8") as f:
            f.write("\n".join(LINHAS))
        print(f"\nRelatório salvo em: {nome}")
    except Exception as e:
        print(f"\nNão consegui salvar o relatório ({e}). Copie o texto acima.")
    try:
        input("\nPressione Enter para fechar...")
    except Exception:
        pass


if __name__ == "__main__":
    main()
