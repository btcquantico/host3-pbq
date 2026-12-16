# -*- coding: utf-8 -*-
import ast
import json
import os
import sys
import tempfile
from pathlib import Path

caminho = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Host3_IA_Central_Reuniao.py")
fonte = open(caminho, encoding="utf-8").read()
arvore = ast.parse(fonte)
alvo = {"carregar_config_local", "salvar_config_local"}
trechos = [ast.get_source_segment(fonte, n) for n in arvore.body if isinstance(n, ast.FunctionDef) and n.name in alvo]
assert len(trechos) == 2

tmp = Path(tempfile.mkdtemp())
ns = {"Path": Path, "json": json, "os": os, "MIN_OPERACAO_USDT": 11.0, "CONFIG_LOCAL_PATH": tmp / "configuracoes_locais.json"}
exec("\n\n".join(trechos), ns)
carregar, salvar, arq = ns["carregar_config_local"], ns["salvar_config_local"], ns["CONFIG_LOCAL_PATH"]
ok = 0


def check(cond, nome):
    global ok
    assert cond, "FALHOU: " + nome
    ok += 1
    print("ok -", nome)


check(carregar() == {}, "sem arquivo: nada é alterado (padrões valem)")
check(salvar(100, 80) is True and carregar() == {"protecao_extrema_pct": 100.0, "max_posicao_usdt": 80.0},
      "grava e relê proteção 100% e máximo 80")
check(not (tmp / "configuracoes_locais.json.tmp").exists(), "não deixa arquivo temporário")
arq.write_text(json.dumps({"protecao_extrema_pct": 0, "max_posicao_usdt": 9}), encoding="utf-8")
check(carregar() == {}, "valores fora da faixa são ignorados")
arq.write_text(json.dumps({"protecao_extrema_pct": 250, "max_posicao_usdt": "abc"}), encoding="utf-8")
check(carregar() == {}, "valores acima de 100 ou texto são ignorados")
arq.write_text(json.dumps({"protecao_extrema_pct": 12}), encoding="utf-8")
check(carregar() == {"protecao_extrema_pct": 12.0}, "chave ausente não atrapalha a outra")
arq.write_text("{quebrado", encoding="utf-8")
check(carregar() == {}, "arquivo corrompido é ignorado sem erro")

# regra da proteção (mesma expressão usada no código)
def bloqueia(pct_painel, variacao):
    limite = float(pct_painel) / 100.0
    return limite < 1.0 and variacao <= -limite


check(bloqueia(6, -0.2797) is True, "padrão 6%: com -27,97% as compras pausam")
check(bloqueia(6, -0.03) is False, "padrão 6%: com -3% continua comprando")
check(bloqueia(100, -0.2797) is False, "100% desativa a proteção")
check(bloqueia(100, -0.99) is False, "100% desativa mesmo com -99%")
check(bloqueia(30, -0.2797) is False and bloqueia(30, -0.31) is True, "30%: pausa só abaixo de -30%")

# o código aplica a regra e o padrão continua 6%
check("_limite_protecao < 1.0 and variacao <= -_limite_protecao" in fonte, "regra nova está no código")
check("\"protecao_extrema_pct\": STOP_LOSS_EMERGENCIA_PCT * 100" in fonte and "STOP_LOSS_EMERGENCIA_PCT = 0.06" in fonte,
      "padrão de fábrica continua 6%")
print(f"\n{ok} verificações passaram.")
