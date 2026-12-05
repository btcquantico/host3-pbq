# -*- coding: utf-8 -*-
import ast
import sys

import os
CAMINHO = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Host3_IA_Central_Reuniao.py")
fonte = open(CAMINHO, encoding="utf-8").read()
arvore = ast.parse(fonte)
alvo = {"extrair_taxas_detalhadas", "_lista_taxas", "completar_taxas_ordem", "ajustar_reserva_pbq_confirmado"}
trechos = [ast.get_source_segment(fonte, n) for n in arvore.body if isinstance(n, ast.FunctionDef) and n.name in alvo]
assert len(trechos) == 4, len(trechos)


class SS(dict):
    __getattr__ = dict.get

    def __setattr__(self, k, v):
        self[k] = v


class ST:
    session_state = SS()


salvos = []
ns = {
    "st": ST, "ATIVO": "BTC/USDT", "AJUSTE_RESERVA_MAX_BTC": 0.00001,
    "agora_str": lambda: "00:00:00",
    "salvar_livro_pbq": lambda: salvos.append(1) or True,
}
exec("\n\n".join(trechos), ns)
ok = 0


def check(cond, nome):
    global ok
    assert cond, "FALHOU: " + nome
    ok += 1
    print("ok -", nome)


# ---------- completar_taxas_ordem
class Ex:
    def __init__(self, trades=None, erro=False):
        self.trades, self.erro = trades, erro

    def fetch_order_trades(self, oid, simbolo):
        if self.erro:
            raise RuntimeError("falha")
        return self.trades


extrair = ns["extrair_taxas_detalhadas"]
completar = ns["completar_taxas_ordem"]

sem_taxa = {"id": "1", "filled": 0.00018, "status": "closed"}
com_taxa = {"id": "1", "filled": 0.00018, "fees": [{"cost": 1.8e-7, "currency": "BTC"}]}
check(completar(Ex(), com_taxa, "1") is com_taxa, "ordem que já tem taxa não é alterada")

r = completar(Ex(), sem_taxa, "1", original=com_taxa)
check(extrair(r)[0] == 1.8e-7, "taxa BTC recuperada da resposta original da criação")
check("fees" not in sem_taxa, "ordem original não é mutada")

orig_info = {"info": {"commission": "0.00000018", "commissionAsset": "BTC"}}
r = completar(Ex(), sem_taxa, "1", original=orig_info)
check(abs(extrair(r)[0] - 1.8e-7) < 1e-15, "taxa recuperada de info.commission da criação")

trades = [{"fee": {"cost": 1.0e-7, "currency": "BTC"}}, {"info": {"commission": "0.00000008", "commissionAsset": "BTC"}}]
r = completar(Ex(trades), sem_taxa, "1", original=None)
check(abs(extrair(r)[0] - 1.8e-7) < 1e-15, "taxa recuperada somando os trades da ordem")

r = completar(Ex(erro=True), sem_taxa, "1", original=None)
check(r is sem_taxa, "falha na consulta devolve a ordem sem quebrar")

bnb = [{"fee": {"cost": 0.0001, "currency": "BNB"}}]
r = completar(Ex(bnb), sem_taxa, "1")
check(extrair(r) == (0.0, 0.0), "taxa em BNB não vira taxa em BTC")

usdt = {"info": {"commission": "0.0109", "commissionAsset": "USDT"}}
r = completar(Ex(), sem_taxa, "1", original=usdt)
check(extrair(r)[1] == 0.0109, "taxa em USDT da venda também é recuperada")


# ---------- ajuste de reserva (números reais do livro)
def lote(i, btc, valor):
    return {"Lote ID": i, "Order ID entrada": i, "BTC": btc, "Valor entrada": valor, "Taxa compra": 0.0}


def novo_estado(livre):
    ST.session_state = ns["st"].session_state = SS(
        entradas_abertas=[
            lote("69149358943", 0.00017982, 10.9701648), lote("69149520519", 0.00016983, 10.4480453),
            lote("69149698102", 0.00016983, 10.4136747), lote("69151702135", 0.00017982, 10.9314018),
            lote("69378757744", 0.00016983, 10.395551), lote("69379229377", 0.00016983, 10.4174912),
        ],
        binance_real_btc_livre=livre, bot_ordens_reconstruidas=[{"id": "x"}],
        chat_historico=[], bot_ajustes_reserva=[],
    )
    return ST.session_state


ajustar = ns["ajustar_reserva_pbq_confirmado"]
s = novo_estado(0.00103860)
total_antes = sum(x["BTC"] for x in s.entradas_abertas)
check(abs(total_antes - 0.00103896) < 1e-12, "lotes somam 0,00103896 BTC como no livro real")
custo_antes = sum(x["Valor entrada"] for x in s.entradas_abertas)
ok_aj, msg = ajustar()
check(ok_aj is True, "ajuste de 36 sat aceito e reserva liberada")
total_depois = sum(x["BTC"] for x in s.entradas_abertas)
check(abs(total_depois - 0.00103860) < 1e-12, "lotes agora somam exatamente o BTC livre")
check(abs(s.entradas_abertas[0]["BTC"] - (0.00017982 - 0.00000036)) < 1e-12, "36 sat saem do lote mais antigo")
check(abs(sum(x["Valor entrada"] for x in s.entradas_abertas) - custo_antes) < 1e-12, "custo pago não muda")
check(s.bot_estado_recuperado is True and s.bot_custo_validado is True, "operações liberadas após o ajuste")
check(len(s.bot_ajustes_reserva) == 1 and abs(s.bot_ajustes_reserva[0]["falta_btc"] - 3.6e-7) < 1e-12, "ajuste registrado no livro")
check(len(salvos) == 1, "livro gravado em disco")
ok2, _ = ajustar()
check(ok2 is False, "segundo clique não ajusta nada (sem falta)")

s = novo_estado(0.00090000)
ok_aj, msg = ajustar()
check(ok_aj is False and abs(sum(x["BTC"] for x in s.entradas_abertas) - 0.00103896) < 1e-12,
      "falta grande (acima de 1 passo) é recusada e nada muda")

s = novo_estado(0.00103896)
ok_aj, msg = ajustar()
check(ok_aj is False and "Não há falta" in msg, "sem falta não há ajuste")

print(f"\n{ok} verificações passaram.")
