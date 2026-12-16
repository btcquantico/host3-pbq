# -*- coding: utf-8 -*-
import ast
import hashlib
import importlib.util
import os
import re
import sys
import time
from datetime import datetime

pasta = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
fonte = open(os.path.join(pasta, "Host3_IA_Central_Reuniao.py"), encoding="utf-8").read()
arv = ast.parse(fonte)
NOMES = {
    "extrair_taxas_detalhadas", "extrair_taxa_order", "registrar_lote_aberto", "_sincronizar_livro_pbq_incremental",
    "compensar_falta_com_poeira", "registrar_compensacao_poeira", "retirar_poeira_do_livro_confirmado", "motivo_nao_comprar",
}
trechos = [ast.get_source_segment(fonte, n) for n in arv.body if isinstance(n, ast.FunctionDef) and n.name in NOMES]
assert len(trechos) == len(NOMES), len(trechos)


class SS(dict):
    __getattr__ = dict.get

    def __setattr__(self, k, v):
        self[k] = v


class ST:
    session_state = SS()


salvos = []
ns = {
    "st": ST, "ATIVO": "BTC/USDT", "hashlib": hashlib, "re": re, "time": time, "datetime": datetime,
    "agora_str": lambda: "00:00:00", "salvar_livro_pbq": lambda: salvos.append(1) or True,
    "fechar_lotes_com_venda": lambda *a, **k: (0, []),
    "BINANCE_MIN_BTC_VENDA": 0.00001, "MAX_COMPENSACOES_POEIRA_DIA": 3, "MIN_OPERACAO_USDT": 11.0,
    "COOLDOWN_SEGUNDOS": 60, "STOP_LOSS_EMERGENCIA_PCT": 0.06,
    "EXECUCAO_REAL_HABILITADA": True, "MODO_REAL_TRADING": True,
}
exec("\n\n".join(trechos), ns)
ok = 0


def check(cond, nome):
    global ok
    assert cond, "FALHOU: " + nome
    ok += 1
    print("ok -", nome)


def lote(i, sat, preco=45000.0):
    btc = sat * 1e-8
    return {"Lote ID": str(i), "Order ID entrada": str(i), "BTC": btc, "Preço entrada": preco,
            "Valor entrada": btc * preco, "Taxa compra": 0.0, "_timestamp_ms": float(i)}


def carteira_do_usuario():
    """6 lotes antigos (103.896 sat) + 2 resíduos de 977 sat, como no livro real."""
    antigos = [17982, 16983, 16983, 17982, 16983, 16983]
    return [lote(i, v) for i, v in enumerate(antigos, 1)] + [lote(101, 977), lote(102, 977)]


def total(lotes):
    return round(sum(x["BTC"] for x in lotes), 8)


def novo_estado(**extra):
    ST.session_state = ns["st"].session_state = SS(chat_historico=[], bot_compensacoes_poeira=[], **extra)
    return ST.session_state


comp = ns["compensar_falta_com_poeira"]

# ---------------- compensação pela poeira
novo_estado()
lotes = carteira_do_usuario()
livre = total(lotes) - 36e-8
novos, valor, det = comp(lotes, livre)
check(abs(valor - 36e-8) < 1e-12 and abs(total(novos) - livre) < 1e-12, "falta de 36 sat é compensada e a soma dos lotes fecha com a carteira")
vendaveis_antes = [(x["Lote ID"], x["BTC"]) for x in lotes if x["BTC"] >= 0.00001]
vendaveis_depois = [(x["Lote ID"], x["BTC"]) for x in novos if x["BTC"] >= 0.00001]
check(vendaveis_antes == vendaveis_depois, "nenhum lote vendável é reduzido")
check(sum(x["BTC"] for x in lotes) == sum(x["BTC"] for x in carteira_do_usuario()), "a lista original não é alterada")

novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 5e-8 * 100)  # 500 sat > poeira de 1.954? não: cabe
check(valor > 0, "500 sat cabem na poeira de 1.954 sat e são compensados")
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 0.000005 * 5)  # 2.500 sat > poeira
check(valor == 0.0 and total(novos) == total(carteira_do_usuario()), "falta maior que a poeira existente: não compensa")
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 0.00022977)
check(valor == 0.0, "falta de 22.977 sat (lote duplicado) continua bloqueando")
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 0.00001)
check(valor == 0.0, "falta de 1 passo inteiro (0,00001) não é compensada")
sem_poeira = [x for x in carteira_do_usuario() if x["BTC"] >= 0.00001]
novos, valor, _ = comp(sem_poeira, total(sem_poeira) - 36e-8)
check(valor == 0.0, "sem poeira não há com o que compensar")
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()))
check(valor == 0.0, "reserva coberta: nada a fazer")

s = novo_estado()
hoje = time.strftime("%Y-%m-%d")
s.bot_compensacoes_poeira = [{"data": hoje}] * 3
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 36e-8)
check(valor == 0.0, "limite de 3 compensações por dia: a quarta volta a bloquear")
s.bot_compensacoes_poeira = [{"data": "2020-01-01"}] * 3
novos, valor, _ = comp(carteira_do_usuario(), total(carteira_do_usuario()) - 36e-8)
check(valor > 0, "compensações de outros dias não contam no limite")

# ---------------- registro no livro e no chat
s = novo_estado()
ns["registrar_compensacao_poeira"](36e-8, [{"lote": "101", "btc": 36e-8}], 1.0)
check(len(s.bot_compensacoes_poeira) == 1 and s.bot_compensacoes_poeira[0]["data"] == hoje, "compensação gravada com data")
check("não bloqueio" in s.chat_historico[-1]["mensagem"], "chat avisa que é aviso, não bloqueio")

# ---------------- integração com a sincronização do livro
class Ex:
    def fetch_orders(self, *a, **k):
        return []

    def fetch_my_trades(self, *a, **k):
        return []

    def fetch_order(self, *a, **k):
        return {}


def sincronizar(livre_sat_a_menos, lotes=None):
    lotes = lotes or carteira_do_usuario()
    t = total(lotes)
    livre = t - livre_sat_a_menos * 1e-8
    s = novo_estado(entradas_abertas=lotes, historico_operacoes=[], bot_entradas_externas=[], bot_btc_externo=0.0,
                    bot_ordens_reconstruidas=[{"id": "x"}], bot_livro_trade_ids=[], bot_livro_ordem_clientes={},
                    bot_livro_ultimo_timestamp=0, binance_real_btc=livre, binance_real_btc_livre=livre)
    ns["_sincronizar_livro_pbq_incremental"](Ex())
    return s


s = sincronizar(36)
check(s.bot_estado_recuperado is True and len(s.bot_compensacoes_poeira) == 1, "sincronização: falta de 36 sat é compensada e libera as operações")
check(abs(sum(x["BTC"] for x in s.entradas_abertas) - (total(carteira_do_usuario()) - 36e-8)) < 1e-12, "sincronização: lotes passam a somar o saldo real")
s = sincronizar(22977)
check(s.bot_estado_recuperado is False and not s.bot_compensacoes_poeira, "sincronização: falta grande continua bloqueando (nada é compensado)")

# ---------------- retirar poeira do livro
s = novo_estado(entradas_abertas=carteira_do_usuario(), binance_real_btc_livre=total(carteira_do_usuario()),
                bot_ordens_reconstruidas=[{"id": "x"}], bot_poeira_retirada=[])
okp, msg = ns["retirar_poeira_do_livro_confirmado"]()
check(okp is True and len(s.entradas_abertas) == 6, "retirar poeira: os 2 resíduos saem do livro e os 6 lotes ficam")
check(abs(s.bot_btc - 0.00103896) < 1e-12 and s.bot_estado_recuperado is True, "retirar poeira: total volta a 0,00103896 e a reserva continua coberta")
check(abs(s.bot_poeira_retirada[0]["btc"] - 0.00001954) < 1e-12, "retirar poeira: valor retirado fica registrado no livro")
okp, msg = ns["retirar_poeira_do_livro_confirmado"]()
check(okp is False, "retirar poeira: sem poeira, nada acontece")

# ---------------- motivo de não comprar
mot = ns["motivo_nao_comprar"]
base = dict(robo_ligado=True, binance_real=True, bot_estado_recuperado=True, bot_custo_validado=True, posicao_aberta=True,
            preco_medio=60000.0, bot_btc=0.001, max_posicao_usdt=60.0, ultima_compra_epoch=0.0,
            binance_real_usdt_livre=22.0, operacao_usdt=11.0, protecao_extrema_pct=6.0)
novo_estado(**{**base, "robo_ligado": False})
check("desligados" in mot("COMPRA", 58000.0), "motivo: robôs desligados")
novo_estado(**{**base, "binance_real": False})
check("não conectada" in mot("COMPRA", 58000.0), "motivo: Binance não conectada")
novo_estado(**{**base, "bot_estado_recuperado": False})
check("reserva PBQ" in mot("COMPRA", 58000.0), "motivo: reserva não validada")
novo_estado(**base)
check("sem consenso" in mot("AGUARDAR", 58000.0), "motivo: Gerente aguardando")
novo_estado(**base)
check("Proteção extrema" in mot("COMPRA", 45000.0), "motivo: proteção extrema ativa (-25%)")
novo_estado(**{**base, "protecao_extrema_pct": 100.0})
check(mot("COMPRA", 45000.0) is None, "motivo: com proteção em 100% e espaço livre, nada impede")
novo_estado(**{**base, "protecao_extrema_pct": 100.0, "bot_btc": 0.0012})
check("Sem espaço" in mot("COMPRA", 55000.0), "motivo: sem espaço na posição (valor 66 > limite 60)")
novo_estado(**{**base, "protecao_extrema_pct": 100.0, "ultima_compra_epoch": time.time()})
check("Intervalo" in mot("COMPRA", 45000.0), "motivo: intervalo entre compras")
novo_estado(**{**base, "protecao_extrema_pct": 100.0, "binance_real_usdt_livre": 5.0})
check("USDT" in mot("COMPRA", 45000.0), "motivo: USDT insuficiente")

# ---------------- IA: validação do formato e nova tentativa
spec = importlib.util.spec_from_file_location("ia_cerebro", os.path.join(pasta, "ia_cerebro.py"))
ia = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ia)
check(ia._analise_valida('{"sinal":"AGUARDAR","resumo":"x"}') is True, "IA: JSON completo é aceito")
check(ia._analise_valida('{ "ativo": "GUARDAR" }') is False, "IA: JSON com chave errada é recusado")
check(ia._analise_valida("```json\n{\"sinal\":\"COMPRA\",\"justificativa\":\"x\"}\n```") is True, "IA: JSON dentro de bloco de código é aceito")
respostas = iter(['{ "ativo": "GUARDAR" }', '{"sinal":"AGUARDAR","confianca":50,"resumo":"ok","riscos":[],"justificativa":"ok"}'])
chamadas = []
ia._chamar_ollama = lambda *a, **k: chamadas.append(1) or next(respostas)
texto = ia.consultar_ia("", {}, pergunta=None)
check(len(chamadas) == 2 and '"sinal"' in texto, "IA: resposta inválida gera uma nova tentativa e usa a válida")
respostas = iter(['{ "ativo": "GUARDAR" }', '{ "x": 1 }'])
try:
    ia.consultar_ia("", {}, pergunta=None)
    check(False, "IA: duas respostas inválidas deveriam levantar erro")
except RuntimeError as e:
    check("fora do formato" in str(e), "IA: duas respostas inválidas viram erro claro, não 'OBSERVADOR 0%'")
chamadas.clear()
ia._chamar_ollama = lambda *a, **k: chamadas.append(1) or "Resposta em texto livre do chat"
texto = ia.consultar_ia("", {}, pergunta="como estamos?")
check(len(chamadas) == 1, "IA: perguntas no chat continuam em texto livre, sem exigir JSON")

print(f"\n{ok} verificações passaram.")
