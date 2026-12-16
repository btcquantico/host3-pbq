# -*- coding: utf-8 -*-
import ast
import hashlib
import re
import sys
import time
from datetime import datetime


class SS(dict):
    __getattr__ = dict.get

    def __setattr__(self, k, v):
        self[k] = v


def carregar(caminho):
    fonte = open(caminho, encoding="utf-8").read()
    arv = ast.parse(fonte)
    nomes = {"extrair_taxas_detalhadas", "extrair_taxa_order", "registrar_lote_aberto", "_sincronizar_livro_pbq_incremental"}
    opcionais = {"compensar_falta_com_poeira", "registrar_compensacao_poeira"}  # só existem nas versões novas
    trechos = [ast.get_source_segment(fonte, n) for n in arv.body if isinstance(n, ast.FunctionDef) and n.name in (nomes | opcionais)]
    achados = {n.name for n in arv.body if isinstance(n, ast.FunctionDef)}
    assert nomes <= achados, nomes - achados

    class ST:
        session_state = SS()

    ns = {
        "st": ST, "ATIVO": "BTC/USDT", "hashlib": hashlib, "re": re, "time": time, "datetime": datetime,
        "agora_str": lambda: "00:00:00", "salvar_livro_pbq": lambda: True,
        "fechar_lotes_com_venda": lambda *a, **k: (0, []),
        "BINANCE_MIN_BTC_VENDA": 0.00001, "MAX_COMPENSACOES_POEIRA_DIA": 3,
    }
    exec("\n\n".join(trechos), ns)
    return ns, ST


def estado_com_lote_ao_vivo(ST, btc_livre):
    """Um lote que a compra ao vivo registrou com o BTC líquido (0,00022977)."""
    ST.session_state = SS(
        entradas_abertas=[{"Lote ID": "900", "Order ID entrada": "900", "BTC": 0.00022977, "Preço entrada": 45000.0,
                           "Valor entrada": 10.35, "Taxa compra": 0.0, "_timestamp_ms": 1_000.0, "Consenso": "AO VIVO"}],
        historico_operacoes=[], bot_entradas_externas=[], bot_btc_externo=0.0, bot_ordens_reconstruidas=[],
        bot_livro_trade_ids=[], bot_livro_ordem_clientes={}, bot_livro_ultimo_timestamp=0,
        binance_real_btc=btc_livre, binance_real_btc_livre=btc_livre,
    )


class Ex:
    def __init__(self, trades, ordens):
        self.trades, self.ordens = trades, ordens

    def fetch_orders(self, *a, **k):
        return self.ordens

    def fetch_my_trades(self, *a, **k):
        return self.trades

    def fetch_order(self, oid, simbolo):
        return {}


def trade(tid, oid, qtd, ts=2_000):
    return {"id": tid, "order": oid, "amount": qtd, "price": 45000.0, "cost": qtd * 45000.0, "timestamp": ts,
            "side": "buy", "fees": [{"cost": round(qtd * 0.001, 8), "currency": "BTC"}]}


ORDEM = [{"id": "900", "clientOrderId": "PBQ_900"}]
UNIDADE = 0.00022977  # 0,00023 comprado menos a taxa de 0,1% em BTC
ok = 0


def check(cond, nome):
    global ok
    assert cond, "FALHOU: " + nome
    ok += 1
    print("ok -", nome)


def soma(ST):
    return round(sum(x["BTC"] for x in ST.session_state.entradas_abertas), 8)


import os
depois = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Host3_IA_Central_Reuniao.py")

# ---- versão CORRIGIDA
ns, ST = carregar(depois)
estado_com_lote_ao_vivo(ST, UNIDADE)
ex = Ex([trade("t1", "900", 0.00023)], ORDEM)
ns["_sincronizar_livro_pbq_incremental"](ex)
check(abs(soma(ST) - UNIDADE) < 1e-12, "corrigida: lote do ao vivo NÃO é duplicado")
check(ST.session_state.bot_estado_recuperado is True, "corrigida: reserva continua coberta")
check(ST.session_state.entradas_abertas[0]["_trade_ids"] == ["t1"], "corrigida: fills ficam registrados no lote")
ns["_sincronizar_livro_pbq_incremental"](ex)
check(abs(soma(ST) - UNIDADE) < 1e-12, "corrigida: repetir a sincronização não muda nada")

# duas compras ao vivo em sequência
ns, ST = carregar(depois)
estado_com_lote_ao_vivo(ST, 2 * UNIDADE)
ST.session_state.entradas_abertas.append({"Lote ID": "901", "Order ID entrada": "901", "BTC": UNIDADE, "Preço entrada": 45100.0,
                                          "Valor entrada": 10.36, "Taxa compra": 0.0, "_timestamp_ms": 3_000.0})
ordens2 = ORDEM + [{"id": "901", "clientOrderId": "PBQ_901"}]
ns["_sincronizar_livro_pbq_incremental"](Ex([trade("t1", "900", 0.00023), trade("t2", "901", 0.00023, 3_000)], ordens2))
check(abs(soma(ST) - 2 * UNIDADE) < 1e-12 and ST.session_state.bot_estado_recuperado is True, "corrigida: duas compras ao vivo ficam em 2 unidades")

# compra feita fora do Host (sem lote): a sincronização cria o lote uma vez só
ns, ST = carregar(depois)
estado_com_lote_ao_vivo(ST, 2 * UNIDADE)
ST.session_state.entradas_abertas = []
ex = Ex([trade("t5", "950", 0.00023)], [{"id": "950", "clientOrderId": "PBQ_950"}])
ns["_sincronizar_livro_pbq_incremental"](ex)
ns["_sincronizar_livro_pbq_incremental"](ex)
check(len(ST.session_state.entradas_abertas) == 1 and abs(soma(ST) - UNIDADE) < 1e-12, "corrigida: lote criado pela sincronização entra uma vez")

# preenchimento parcial que chega depois continua somando
ns, ST = carregar(depois)
estado_com_lote_ao_vivo(ST, UNIDADE)
ST.session_state.entradas_abertas = []
ordem_p = [{"id": "960", "clientOrderId": "PBQ_960"}]
ns["_sincronizar_livro_pbq_incremental"](Ex([trade("p1", "960", 0.00010)], ordem_p))
ns["_sincronizar_livro_pbq_incremental"](Ex([trade("p1", "960", 0.00010), trade("p2", "960", 0.00013, 2_500)], ordem_p))
esperado = (0.00010 - 0.0000001) + (0.00013 - 0.00000013)
check(abs(soma(ST) - esperado) < 1e-12, "corrigida: fill parcial tardio é somado uma única vez")

print(f"\n{ok} verificações passaram.")
