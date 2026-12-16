# -*- coding: utf-8 -*-
"""Testa, com o AppTest do Streamlit, o trecho REAL da barra lateral do Host e o padrão das tabelas.

Garante que mexer nos campos não liga o robô sozinho e que as tabelas aceitam o parâmetro de altura
nas versões novas do Streamlit. Requer: pip install streamlit"""
import os
import sys
import tempfile

from streamlit.testing.v1 import AppTest

caminho = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Host3_IA_Central_Reuniao.py")
src = open(caminho, encoding="utf-8").read()
a = src.index("def _sincronizar_widget(nome_estado, chave_widget):")
fim = "    salvar_config_local(st.session_state.protecao_extrema_pct, st.session_state.max_posicao_usdt)\n"
b = src.index(fim) + len(fim)

pasta = tempfile.mkdtemp()
arq = os.path.join(pasta, "lateral_real.py")
open(arq, "w", encoding="utf-8").write(
    "import streamlit as st\n"
    "MIN_OPERACAO_USDT = 11.0\n"
    "def salvar_config_local(p, m):\n    pass\n"
    "for _k, _v in {'robo_ligado': False, 'perfil': 'Conservador', 'operacao_usdt': 11.0,\n"
    "               'max_posicao_usdt': 60.0, 'protecao_extrema_pct': 6.0}.items():\n"
    "    st.session_state.setdefault(_k, _v)\n" + src[a:b]
)

ok = 0


def check(cond, nome):
    global ok
    assert cond, "FALHOU: " + nome
    ok += 1
    print("ok -", nome)


def campo(at, inicio):
    return [n for n in at.sidebar.number_input if n.label.startswith(inicio)][0]


def toggle(at):
    return [t for t in at.sidebar.toggle if "Robôs ligados" in t.label][0]


at = AppTest.from_file(arq, default_timeout=30).run()
check(not at.exception, "trecho real da barra lateral roda sem erro")
for rot, val in (("Máximo da posição", 80.0), ("Proteção extrema", 100.0), ("Capital por entrada", 12.0), ("Proteção extrema", 12.0)):
    campo(at, rot).set_value(val).run()
    check(not at.exception and toggle(at).value is False and at.session_state["robo_ligado"] is False,
          f"mexer em '{rot}' não liga o robô")
    check(abs(campo(at, rot).value - val) < 1e-9, f"'{rot}' guarda o valor digitado")
toggle(at).set_value(True).run()
campo(at, "Máximo da posição").set_value(70.0).run()
check(toggle(at).value is True, "mexer em campo com o robô ligado não o desliga")
at.session_state["robo_ligado"] = False
at.run()
check(toggle(at).value is False, "robô desligado pelo código aparece no botão")
at.session_state["max_posicao_usdt"] = 55.0
at.run()
check(abs(campo(at, "Máximo da posição").value - 55.0) < 1e-9, "mudança feita pelo código aparece no campo")

# tabelas: só passa 'height' quando passa de 10 linhas (versões novas recusam height=None)
tabela = (
    "import pandas as pd\nimport streamlit as st\n"
    "n = st.session_state.get('n', 3)\n"
    "df = pd.DataFrame({'a': range(n)})\n"
    "st.dataframe(df, hide_index=True, **({'height': 390} if len(df) > 10 else {}))\n"
)
arq2 = os.path.join(pasta, "tabela.py")
open(arq2, "w", encoding="utf-8").write(tabela)
for n in (3, 10, 11, 60):
    t = AppTest.from_file(arq2, default_timeout=30)
    t.session_state["n"] = n
    t.run()
    check(not t.exception, f"tabela com {n} linhas é desenhada sem erro")
check("**({\"height\": 390}" in src and "height=(390 if" not in src, "o Host não usa mais height=None")

print(f"\n{ok} verificações passaram.")
