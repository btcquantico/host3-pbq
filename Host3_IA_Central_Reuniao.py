import json
import os
import re
import hashlib
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

import ccxt
import pandas as pd
import streamlit as st
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ia_cerebro import consultar_ia, consultar_reuniao, resumir_snapshot_ia

# Um trabalhador em segundo plano evita travar o painel a cada consulta da IA.
_IA_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ia-central")

try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    st_autorefresh = None


# ============================================================
# CONFIGURAÇÃO DA PÁGINA
# ============================================================

st.set_page_config(
    page_title="Plataforma Bitcoin Quântica",
    page_icon="₿",
    layout="wide",
)

# Mantém a interface visível durante os reruns dos fragments do Streamlit.
st.markdown("""
<style>
/* O Streamlit pode reduzir a opacidade do bloco que está sendo atualizado.
   Como este painel atualiza automaticamente, mantemos a área totalmente visível. */
[data-stale="true"],
[data-testid="stAppViewBlockContainer"],
[data-testid="stAppViewContainer"],
[data-testid="stMainBlockContainer"] {
    opacity: 1 !important;
    filter: none !important;
}
</style>
""", unsafe_allow_html=True)



# ============================================================
# CONFIGURAÇÕES GERAIS
# ============================================================

REFRESH_SEGUNDOS = 5

ATIVO = "BTC/USDT"
TIMEFRAME = "1m"

SIM_USDT_INICIAL = 0.00

MIN_OPERACAO_USDT = 11.00
OPERACAO_PADRAO_USDT = 11.00

MAX_POSICAO_USDT_PADRAO = 60.00

BINANCE_FEE_PCT = 0.001
PLATFORM_FEE_PCT = 0.001

MIN_NET_EDGE_PCT = 0.0020

STOP_LOSS_PCT = 0.008
TAKE_PROFIT_PCT = 0.03
MIN_LUCRO_LIQUIDO_VENDA_PCT = 0.03
# Menor quantidade de BTC que a Binance aceita vender no par BTC/USDT.
BINANCE_MIN_BTC_VENDA = 0.00001
# Ajuste manual de reserva: no máximo 1 passo mínimo de quantidade da Binance.
AJUSTE_RESERVA_MAX_BTC = 0.00001

# Proteção extrema: não é usada como saída normal. A posição é mantida
# durante quedas comuns para preservar a estratégia de acumulação.
STOP_LOSS_EMERGENCIA_PCT = 0.06

COOLDOWN_SEGUNDOS = 60

# Ajustes do painel que devem valer depois de reiniciar o Host. Arquivo opcional,
# local e sem segredos: configuracoes_locais.json (ao lado deste programa).
CONFIG_LOCAL_PATH = Path(__file__).with_name("configuracoes_locais.json")


def carregar_config_local():
    """Lê configuracoes_locais.json. Valores inválidos ou fora da faixa são ignorados."""
    try:
        if not CONFIG_LOCAL_PATH.exists():
            return {}
        dados = json.loads(CONFIG_LOCAL_PATH.read_text(encoding="utf-8"))
        saida = {}
        try:
            pct = float(dados.get("protecao_extrema_pct"))
            if 1.0 <= pct <= 100.0:
                saida["protecao_extrema_pct"] = pct
        except (TypeError, ValueError):
            pass
        try:
            maximo = float(dados.get("max_posicao_usdt"))
            if MIN_OPERACAO_USDT <= maximo <= 5000.0:
                saida["max_posicao_usdt"] = maximo
        except (TypeError, ValueError):
            pass
        return saida
    except Exception:
        return {}


def salvar_config_local(protecao_pct, max_posicao):
    """Grava os ajustes do painel de forma atômica. Retorna True se gravou."""
    try:
        tmp = CONFIG_LOCAL_PATH.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"protecao_extrema_pct": float(protecao_pct), "max_posicao_usdt": float(max_posicao)},
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, CONFIG_LOCAL_PATH)
        return True
    except Exception:
        return False
REFRESH_SEGUNDOS = 5

# MODO REAL: o botão lateral é a autorização explícita para operar.
# A API deve ter Spot Trading habilitado e saques/transferências desabilitados.
# O código não possui chamadas de saque ou transferência.
MODO_REAL_TRADING = True
EXECUCAO_REAL_HABILITADA = True  # HABILITADO: ordens reais Spot podem ser enviadas quando o usuário autorizar no painel.

# Movimentos externos (fora do robô) que VOCÊ confirma no seu extrato da Binance:
# pagamentos do cartão que debitam BTC, conversões de pequenas quantias, resgates
# do Earn etc. Ficam num arquivo opcional e local, movimentos_externos_locais.json,
# ao lado deste programa (veja movimentos_externos_locais.exemplo.json). Esse arquivo
# nunca deve ser publicado. Servem SOMENTE para reconciliar o saldo; não entram nos
# lotes, no preço médio nem na meta de lucro do PBQ.
MOVIMENTOS_EXTERNOS_ERRO = ""


def carregar_movimentos_externos_locais():
    """Lê movimentos_externos_locais.json (opcional). Retorna (entradas, saidas)."""
    global MOVIMENTOS_EXTERNOS_ERRO
    caminho = Path(__file__).with_name("movimentos_externos_locais.json")
    if not caminho.exists():
        return [], []
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        entradas = [dict(x) for x in (dados.get("entradas") or [])]
        saidas = []
        for x in (dados.get("saidas") or []):
            x = dict(x)
            if "timestamp" not in x and x.get("data"):
                x["timestamp"] = datetime.strptime(x["data"], "%d/%m/%Y %H:%M:%S").timestamp() * 1000
            saidas.append(x)
        return entradas, saidas
    except Exception as erro:
        MOVIMENTOS_EXTERNOS_ERRO = f"{type(erro).__name__}: {erro}"
        return [], []


ENTRADAS_EXTERNAS_CONFIRMADAS, SAIDAS_EXTERNAS_CONFIRMADAS = carregar_movimentos_externos_locais()


# ============================================================
# ESTADO DA SESSÃO
# ============================================================

def inicializar_estado():

    defaults = {
        "sim_usdt": SIM_USDT_INICIAL,
        "sim_btc": 0.0,  # legado; não é usado para execução real
        "bot_btc": 0.0,
        "bot_custo_usdt": 0.0,
        "bot_preco_medio": 0.0,
        "bot_ultima_ordem_id": None,
        "bot_ordens": [],

        "posicao_aberta": False,

        "preco_entrada": 0.0,
        "preco_medio": 0.0,

        "capital_total_posicao": 0.0,
        "entradas_posicao": 0,

        "taxas_binance_compra": 0.0,
        "taxas_plataforma_compra": 0.0,

        "entradas_abertas": [],

        "historico_operacoes": [],
        "historico_decisoes": [],

        "ciclos": 0,
        "oportunidades": 0,
        "oportunidades_compra": 0,
        "oportunidades_venda": 0,
        "operacoes_executadas": 0,
        "operacoes_bloqueadas": 0,

        "lucro_total": 0.0,
        "prejuizo_total": 0.0,

        "receita_plataforma": 0.0,
        "taxas_binance_total": 0.0,

        "robo_ligado": False,

        "perfil": "Moderado",

        "operacao_usdt": OPERACAO_PADRAO_USDT,

        "max_posicao_usdt": MAX_POSICAO_USDT_PADRAO,

        "protecao_extrema_pct": STOP_LOSS_EMERGENCIA_PCT * 100,

        "cooldown_ate": 0.0,

        "ultimo_snapshot": None,
        "ultimo_snapshot_hora": None,
        "medo_ganancia_valor": None,
        "medo_ganancia_classificacao": "Indisponível",

        "ultimo_ciclo_epoch": 0.0,
        "ultima_compra_epoch": 0.0,
        "ultima_venda_epoch": 0.0,
        "ordem_compra_em_andamento": False,
        "ordem_venda_em_andamento": False,

        "snapshot_entrada": None,

        "chat_historico": [],

        # IA Central — chave mantida apenas na sessão, sem gravar no código.
        "ia_api_key": "",
        "ia_modelo": "qwen2.5:3b",
        "ia_ativa": True,
        "ia_status": "Desativada",
        "ia_ultima_analise": None,
        "ia_ultima_analise_epoch": 0.0,
        "ia_ultima_solicitacao_epoch": 0.0,
        "ia_future": None,
        "ia_forcar_analise": False,
        "ia_erro": None,
        "ia_pergunta_pendente": None,

        # Telegram — notificações de compras e vendas reais
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "telegram_notificacoes": False,
        "telegram_ultima_mensagem": None,

        # Binance real
        "binance_api_key": "",
        "binance_api_secret": "",
        "binance_real_epoch": 0.0,
        "binance_real": None,
        "binance_real_erro": None,
        "binance_real_ultima_atualizacao": None,
        "binance_real_usdt": 0.0,
        "binance_real_btc": 0.0,
        "binance_real_usdt_livre": 0.0,
        "binance_real_btc_livre": 0.0,
        "binance_real_valor_btc": 0.0,
        "binance_real_patrimonio": 0.0,
        "binance_real_ativos": [],
        "binance_real_diagnostico": None,
        "binance_api_permissoes": None,

        "bot_estado_recuperado": False,
        "bot_recuperacao_hora": None,
        "bot_recuperacao_diagnostico": None,
        "bot_movimentacoes_externas": [],
        "bot_ordens_reconstruidas": [],
        "bot_btc_externo": 0.0,
        "bot_entradas_externas": [],
        "bot_custo_validado": False,
        "bot_livro_carregado": False,
        "bot_livro_ultimo_timestamp": 0,
        "bot_livro_trade_ids": [],
        "bot_livro_ordem_clientes": {},
        "bot_ajustes_reserva": [],
        "bot_compensacoes_poeira": [],
        "bot_poeira_retirada": [],

        "ultima_atualizacao_tela": time.time(),
    }

    for chave, valor in defaults.items():

        if chave not in st.session_state:
            st.session_state[chave] = valor

    if not st.session_state.get("config_local_aplicada"):
        for chave, valor in carregar_config_local().items():
            st.session_state[chave] = valor
        st.session_state.config_local_aplicada = True


inicializar_estado()

# Migra o identificador antigo inválido para o modelo padrão econômico.
# O usuário ainda pode selecionar outro modelo habilitado na API.
if str(st.session_state.get("ia_modelo", "")).strip() in ("gpt-6", "gpt-6-luna", ""):
    st.session_state.ia_modelo = "qwen2.5:3b"


# ============================================================
# FUNÇÕES AUXILIARES
# ============================================================

def agora_str():
    return datetime.now().strftime("%H:%M:%S")


def formatar_usdt(valor):
    return f"${valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def formatar_btc(valor):
    return f"{valor:.8f} BTC"


def obter_ticker(exchange):
    return exchange.fetch_ticker(ATIVO)


def obter_candles(exchange, limite=200):

    ohlcv = exchange.fetch_ohlcv(
        ATIVO,
        timeframe=TIMEFRAME,
        limit=limite,
    )

    df = pd.DataFrame(
        ohlcv,
        columns=[
            "timestamp",
            "open",
            "high",
            "low",
            "close",
            "volume",
        ],
    )

    df["datetime"] = pd.to_datetime(
        df["timestamp"],
        unit="ms",
    )

    return df


def obter_regras_mercado(exchange):

    try:

        mercado = exchange.market(ATIVO)

        limits = mercado.get("limits", {})

        custo_minimo = (
            limits.get("cost", {}).get("min")
            or MIN_OPERACAO_USDT
        )

        quantidade_minima = (
            limits.get("amount", {}).get("min")
            or 0.0
        )

        return {
            "min_cost": float(custo_minimo),
            "min_amount": float(quantidade_minima),
        }

    except Exception:

        return {
            "min_cost": MIN_OPERACAO_USDT,
            "min_amount": 0.0,
        }


# ============================================================
# BINANCE PÚBLICA
# ============================================================

@st.cache_resource
def criar_binance_publica():

    exchange = ccxt.binance({
        "enableRateLimit": True,
        "options": {
            "defaultType": "spot",
        },
    })

    exchange.load_markets()

    return exchange


# ============================================================
# BINANCE PRIVADA — SOMENTE LEITURA
# ============================================================

def criar_binance_privada(api_key, api_secret):

    if not api_key or not api_secret:
        return None

    exchange = ccxt.binance({
        "apiKey": api_key.strip(),
        "secret": api_secret.strip(),
        "enableRateLimit": True,
        "timeout": 7000,
        "options": {
            "defaultType": "spot",
            "adjustForTimeDifference": True,
            "recvWindow": 60000,
        },
    })

    return exchange


def ler_binance_real(api_key=None, api_secret=None, preservar_conexao=False):
    """
    Valida a API privada da Binance e lê a carteira Spot.
    Nenhuma ordem é enviada nesta função.
    """
    # Em atualização automática, mantém a conexão e o último saldo válidos
    # enquanto a nova leitura está sendo feita. Em conexão/teste manual,
    # começa em estado desconectado para validar a nova chave.
    conexao_anterior = st.session_state.get("binance_real") is True
    if not preservar_conexao:
        st.session_state.binance_real = False
    st.session_state.binance_real_erro = None
    st.session_state.binance_private_exchange_ok = conexao_anterior
    st.session_state.binance_real_diagnostico = None

    api_key = (api_key or "").strip()
    api_secret = (api_secret or "").strip()

    if not api_key or not api_secret:
        st.session_state.binance_real_erro = "Informe a API Key e o API Secret."
        st.session_state.binance_real_diagnostico = "Credenciais não preenchidas."
        return False

    exchange = criar_binance_privada(api_key, api_secret)

    if exchange is None:
        st.session_state.binance_real_erro = "Não foi possível criar a conexão privada."
        st.session_state.binance_real_diagnostico = "Falha ao criar objeto CCXT Binance."
        return False

    try:
        st.session_state.binance_real_diagnostico = "Credenciais recebidas. Validando autenticação..."

        exchange.check_required_credentials()

        st.session_state.binance_real_diagnostico = (
            "Credenciais presentes. Consultando o saldo real da conta Spot na Binance..."
        )

        # Chamada privada REAL. Somente leitura: nenhuma ordem é enviada.
        # Timeout curto para nunca deixar o painel preso indefinidamente.
        balance = exchange.fetch_balance({
            "type": "spot",
            "recvWindow": 60000,
        })

        # A leitura da carteira já comprova autenticação. A consulta de restrições
        # da API é pesada e não será repetida a cada refresh de 5 segundos.

        total = balance.get("total", {}) or {}
        free = balance.get("free", {}) or {}
        used = balance.get("used", {}) or {}

        # Fallback para a resposta bruta da Binance.
        info = balance.get("info", {}) or {}
        raw_balances = info.get("balances", []) or {}

        if not total and isinstance(raw_balances, list):
            for item in raw_balances:
                moeda = item.get("asset")
                if not moeda:
                    continue
                try:
                    livre = float(item.get("free", 0) or 0)
                    bloqueado = float(item.get("locked", 0) or 0)
                except Exception:
                    continue
                total[moeda] = livre + bloqueado
                free[moeda] = livre
                used[moeda] = bloqueado

        usdt_total = float(total.get("USDT", 0) or 0)
        btc_total = float(total.get("BTC", 0) or 0)
        usdt_free = float(free.get("USDT", 0) or 0)
        btc_free = float(free.get("BTC", 0) or 0)

        if isinstance(raw_balances, list):
            for item in raw_balances:
                moeda = item.get("asset")
                if moeda not in ("USDT", "BTC"):
                    continue
                try:
                    livre = float(item.get("free", 0) or 0)
                    bloqueado = float(item.get("locked", 0) or 0)
                except Exception:
                    continue
                if moeda == "USDT":
                    usdt_free = livre
                    usdt_total = livre + bloqueado
                elif moeda == "BTC":
                    btc_free = livre
                    btc_total = livre + bloqueado

        btc_usdt = 0.0
        try:
            # Preço é público; não fazemos outra chamada privada aqui.
            ticker_publico = binance_publica.fetch_ticker(ATIVO)
            btc_usdt = float(ticker_publico.get("last") or ticker_publico.get("close") or 0)
        except Exception:
            btc_usdt = 0.0

        valor_btc = btc_total * btc_usdt
        patrimonio_usdt_btc = usdt_total + valor_btc

        ativos = []
        for moeda, valor in total.items():
            try:
                valor_float = float(valor or 0)
            except Exception:
                valor_float = 0.0
            if valor_float <= 0:
                continue
            ativos.append({
                "Ativo": moeda,
                "Total": valor_float,
                "Livre": float(free.get(moeda, 0) or 0),
                "Em uso": float(used.get(moeda, 0) or 0),
            })

        st.session_state.binance_real = True
        st.session_state.binance_real_erro = None
        st.session_state.binance_private_exchange_ok = True
        st.session_state.binance_real_usdt = usdt_total
        st.session_state.binance_real_btc = btc_total
        st.session_state.binance_real_usdt_livre = usdt_free
        st.session_state.binance_real_btc_livre = btc_free
        st.session_state.binance_real_valor_btc = valor_btc
        st.session_state.binance_real_patrimonio = patrimonio_usdt_btc
        st.session_state.binance_real_ativos = ativos
        st.session_state.binance_real_ultima_atualizacao = agora_str()
        st.session_state.binance_real_diagnostico = (
            "API autenticada e carteira Spot lida com sucesso."
        )
        return True

    except ccxt.AuthenticationError as e:
        st.session_state.binance_real = False
        st.session_state.binance_private_exchange_ok = False
        st.session_state.binance_real_erro = (
            f"Binance recusou a autenticação da conta: {type(e).__name__}: {e}"
        )
        st.session_state.binance_real_diagnostico = (
            "A chave foi recebida pelo painel, mas a chamada privada da Binance foi recusada. "
            "Verifique se a API Key e Secret pertencem à mesma chave, se a restrição de IP "
            "permite este computador e se a chave possui permissão de leitura."
        )
    except ccxt.PermissionDenied as e:
        st.session_state.binance_real = False
        st.session_state.binance_private_exchange_ok = False
        st.session_state.binance_real_erro = (
            f"Permissão negada pela Binance: {type(e).__name__}: {e}"
        )
        st.session_state.binance_real_diagnostico = (
            "A chave respondeu, mas a Binance negou a permissão para este endpoint."
        )
    except ccxt.NetworkError as e:
        st.session_state.binance_real_erro = (
            f"Erro de rede ao acessar a Binance: {type(e).__name__}: {e}"
        )
        st.session_state.binance_real_diagnostico = (
            "Não foi possível completar a chamada à Binance. Verifique internet, "
            "firewall, VPN/proxy e disponibilidade do serviço."
        )
    except Exception as e:
        st.session_state.binance_real_erro = (
            f"Falha ao ler a carteira Binance: {type(e).__name__}: {e}"
        )
        st.session_state.binance_real_diagnostico = (
            "Erro técnico retornado durante a chamada privada."
        )

    return False


# ============================================================
# MEDO & GANÂNCIA
# ============================================================

@st.cache_data(ttl=300)
def obter_medo_ganancia():
    """Lê o índice diário de Medo & Ganância (0-100)."""
    import json
    from urllib.request import Request, urlopen

    url = "https://api.alternative.me/fng/?limit=1"
    req = Request(url, headers={"User-Agent": "PlataformaBitcoinQuantica/1.0"})

    try:
        with urlopen(req, timeout=5) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
        item = dados.get("data", [{}])[0]
        return int(item.get("value")), str(item.get("value_classification", "Indisponível"))
    except Exception:
        return None, "Indisponível"


def aplicar_filtro_medo_ganancia(consenso, analises, valor):
    """Usa Medo & Ganância como filtro, nunca como ordem de venda."""
    if valor is None:
        return consenso, "Índice indisponível — sem filtro de sentimento."

    # Ganância extrema: não perseguir preço. Exige uma nova oportunidade
    # mais limpa antes de abrir outra posição.
    if valor >= 75 and consenso == "COMPRA":
        return "AGUARDAR", "Ganância extrema — evitar perseguir preço; aguardar oportunidade mais limpa."

    # Medo extremo: compra somente com os três robôs técnicos confirmando
    # e o robô de risco aprovando.
    if valor <= 24 and consenso == "COMPRA":
        fortes = sum(analises[n]["sinal"] == "COMPRA" for n in ("Técnico", "Fluxo", "Macro"))
        risco_aprovado = analises["Risco"]["sinal"] == "APROVAR"
        if fortes < 3 or not risco_aprovado:
            return "AGUARDAR", "Medo extremo — aguardando confirmação completa dos robôs."

    if 25 <= valor <= 44 and consenso == "COMPRA":
        return consenso, "Medo — compras permitidas apenas com confirmação dos robôs."

    if 56 <= valor <= 74 and consenso == "COMPRA":
        return consenso, "Ganância moderada/alta — compra permitida com confirmação; filtro não bloqueia."

    return consenso, "Sentimento sem bloqueio adicional."


# ============================================================
# INDICADORES
# ============================================================

def calcular_indicadores(df):

    df = df.copy()

    df["ma5"] = df["close"].rolling(5).mean()
    df["ma20"] = df["close"].rolling(20).mean()

    df["ret_3"] = df["close"].pct_change(3)
    df["ret_10"] = df["close"].pct_change(10)

    df["volume_media20"] = (
        df["volume"].rolling(20).mean()
    )

    return df


# ============================================================
# FIBONACCI — CAMADA DE CONFIRMAÇÃO
# ============================================================

def calcular_fibonacci(df, tolerancia_pct=0.0035):
    """
    Calcula retrações de Fibonacci a partir do swing de maior relevância
    encontrado nos candles recentes. Fibonacci é confirmação, não gatilho
    independente de ordem.
    """
    if df is None or len(df) < 20:
        return {
            "sinal": "AGUARDAR",
            "zona": "INDEFINIDA",
            "nivel_proximo": None,
            "preco_nivel": None,
            "distancia_pct": None,
            "tendencia": "Indefinida",
            "swing_high": None,
            "swing_low": None,
            "motivo": "Dados insuficientes para calcular Fibonacci",
            "niveis": {},
        }

    janela = df.tail(min(200, len(df))).reset_index(drop=True)
    idx_high = int(janela["high"].idxmax())
    idx_low = int(janela["low"].idxmin())
    swing_high = float(janela.loc[idx_high, "high"])
    swing_low = float(janela.loc[idx_low, "low"])
    preco = float(janela.iloc[-1]["close"])

    faixa = swing_high - swing_low
    if faixa <= 0 or preco <= 0:
        return {
            "sinal": "AGUARDAR",
            "zona": "INDEFINIDA",
            "nivel_proximo": None,
            "preco_nivel": None,
            "distancia_pct": None,
            "tendencia": "Indefinida",
            "swing_high": swing_high,
            "swing_low": swing_low,
            "motivo": "Faixa de preço inválida para Fibonacci",
            "niveis": {},
        }

    # Se o fundo veio antes do topo, estamos medindo uma alta e os níveis
    # abaixo do topo funcionam como regiões de suporte/retração.
    alta = idx_low < idx_high
    tendencia = "Alta" if alta else "Baixa"

    # Convenção visual fixa: 0% = FUNDO e 100% = TOPO.
    # Assim topo e fundo nunca ficam invertidos na leitura do painel.
    niveis = {
        "0.0%": swing_low,
        "23.6%": swing_low + faixa * 0.236,
        "38.2%": swing_low + faixa * 0.382,
        "50.0%": swing_low + faixa * 0.500,
        "61.8%": swing_low + faixa * 0.618,
        "78.6%": swing_low + faixa * 0.786,
        "100.0%": swing_high,
    }

    # Níveis intermediários são as zonas principais de decisão.
    candidatos = {
        "23.6%": niveis["23.6%"],
        "38.2%": niveis["38.2%"],
        "50.0%": niveis["50.0%"],
        "61.8%": niveis["61.8%"],
        "78.6%": niveis["78.6%"],
    }

    nivel_proximo = None
    preco_nivel = None
    distancia_pct = None
    menor_distancia = float("inf")

    for nome, nivel in candidatos.items():
        distancia = abs(preco / nivel - 1) if nivel else float("inf")
        if distancia < menor_distancia:
            menor_distancia = distancia
            nivel_proximo = nome
            preco_nivel = nivel
            distancia_pct = distancia

    perto = distancia_pct is not None and distancia_pct <= tolerancia_pct

    if alta:
        zona = "SUPORTE" if perto else "NEUTRA"
        sinal = "CONFIRMA" if perto else "AGUARDAR"
        motivo = (
            f"Alta recente — preço próximo da retração {nivel_proximo}, "
            "região de suporte Fibonacci."
            if perto else
            "Preço fora das principais retrações Fibonacci; sem confirmação adicional."
        )
    else:
        zona = "RESISTÊNCIA" if perto else "NEUTRA"
        sinal = "ALERTA" if perto else "AGUARDAR"
        motivo = (
            f"Baixa recente — preço próximo da retração {nivel_proximo}, "
            "região de resistência Fibonacci."
            if perto else
            "Preço fora das principais retrações Fibonacci; sem confirmação adicional."
        )

    return {
        "sinal": sinal,
        "zona": zona,
        "nivel_proximo": nivel_proximo,
        "preco_nivel": preco_nivel,
        "distancia_pct": distancia_pct,
        "tendencia": tendencia,
        "swing_high": swing_high,
        "swing_low": swing_low,
        "motivo": motivo,
        "niveis": niveis,
    }


def aplicar_filtro_fibonacci(consenso, fibonacci):
    """
    Usa Fibonacci apenas como confirmação/defesa do consenso existente.
    Nunca cria uma ordem sozinho.
    """
    if not fibonacci:
        return consenso, "Fibonacci indisponível — sem filtro adicional."

    zona = fibonacci.get("zona", "INDEFINIDA")
    nivel = fibonacci.get("nivel_proximo") or "—"

    if consenso == "COMPRA" and zona == "RESISTÊNCIA":
        return (
            "AGUARDAR",
            f"Fibonacci em resistência ({nivel}) — compra bloqueada até nova confirmação."
        )

    if consenso == "VENDA" and zona == "SUPORTE":
        return (
            "AGUARDAR",
            f"Fibonacci em suporte ({nivel}) — venda bloqueada até nova confirmação."
        )

    if consenso == "COMPRA" and zona == "SUPORTE":
        return (
            "COMPRA",
            f"Fibonacci confirma compra próxima do suporte {nivel}."
        )

    if consenso == "VENDA" and zona == "RESISTÊNCIA":
        return (
            "VENDA",
            f"Fibonacci confirma venda próxima da resistência {nivel}."
        )

    return consenso, "Fibonacci neutro — consenso dos robôs permanece válido."


# ============================================================
# ROBÔ TÉCNICO
# ============================================================

def robo_tecnico(df):

    ultima = df.iloc[-1]

    ma5 = ultima["ma5"]
    ma20 = ultima["ma20"]
    ret3 = ultima["ret_3"]

    if pd.isna(ma5) or pd.isna(ma20) or pd.isna(ret3):
        return {
            "nome": "Técnico",
            "sinal": "AGUARDAR",
            "motivo": "Dados insuficientes",
        }

    if ma5 > ma20 and ret3 > 0:

        return {
            "nome": "Técnico",
            "sinal": "COMPRA",
            "motivo": "MA5 acima da MA20 + momentum positivo",
        }

    if ma5 < ma20 and ret3 < 0:

        return {
            "nome": "Técnico",
            "sinal": "VENDA",
            "motivo": "MA5 abaixo da MA20 + momentum negativo",
        }

    return {
        "nome": "Técnico",
        "sinal": "AGUARDAR",
        "motivo": "Sem confirmação técnica",
    }


# ============================================================
# ROBÔ FLUXO
# ============================================================

def robo_fluxo(df):

    ultima = df.iloc[-1]

    volume = ultima["volume"]
    media = ultima["volume_media20"]
    ret3 = ultima["ret_3"]

    if pd.isna(media) or pd.isna(ret3):

        return {
            "nome": "Fluxo",
            "sinal": "AGUARDAR",
            "motivo": "Dados insuficientes",
        }

    volume_forte = volume > media * 1.15

    if volume_forte and ret3 > 0:

        return {
            "nome": "Fluxo",
            "sinal": "COMPRA",
            "motivo": "Volume forte + fluxo comprador",
        }

    if volume_forte and ret3 < 0:

        return {
            "nome": "Fluxo",
            "sinal": "VENDA",
            "motivo": "Volume forte + fluxo vendedor",
        }

    return {
        "nome": "Fluxo",
        "sinal": "AGUARDAR",
        "motivo": "Fluxo sem confirmação",
    }


# ============================================================
# ROBÔ MACRO
# ============================================================

def robo_macro(df):

    ultima = df.iloc[-1]

    ret10 = ultima["ret_10"]

    if pd.isna(ret10):

        return {
            "nome": "Macro",
            "sinal": "AGUARDAR",
            "motivo": "Dados insuficientes",
        }

    if ret10 > 0.002:

        return {
            "nome": "Macro",
            "sinal": "COMPRA",
            "motivo": "Momentum de 10 períodos positivo",
        }

    if ret10 < -0.002:

        return {
            "nome": "Macro",
            "sinal": "VENDA",
            "motivo": "Momentum de 10 períodos negativo",
        }

    return {
        "nome": "Macro",
        "sinal": "AGUARDAR",
        "motivo": "Cenário macro neutro",
    }


# ============================================================
# ROBÔ RISCO
# ============================================================

def robo_risco(df):

    ultima = df.iloc[-1]

    ret3 = ultima["ret_3"]

    if pd.isna(ret3):

        return {
            "nome": "Risco",
            "sinal": "AGUARDAR",
            "motivo": "Dados insuficientes",
        }

    volatilidade = abs(ret3)

    if 0.0002 <= volatilidade <= 0.01:

        return {
            "nome": "Risco",
            "sinal": "APROVAR",
            "motivo": "Movimento dentro dos limites",
        }

    return {
        "nome": "Risco",
        "sinal": "AGUARDAR",
        "motivo": "Risco/volatilidade fora do limite",
    }


# ============================================================
# CONSENSO
# ============================================================

def obter_consenso(analises):

    tecnico = analises["Técnico"]["sinal"]
    fluxo = analises["Fluxo"]["sinal"]
    macro = analises["Macro"]["sinal"]
    risco = analises["Risco"]["sinal"]

    compras = [
        tecnico == "COMPRA",
        fluxo == "COMPRA",
        macro == "COMPRA",
    ]

    vendas = [
        tecnico == "VENDA",
        fluxo == "VENDA",
        macro == "VENDA",
    ]

    total_compras = sum(compras)
    total_vendas = sum(vendas)

    if total_compras >= 3 and risco == "APROVAR":

        return "COMPRA"

    if total_vendas >= 3:

        return "VENDA"

    return "AGUARDAR"


# ============================================================
# MARGEM / CUSTOS
# ============================================================

def margem_necessaria():

    custos = (
        BINANCE_FEE_PCT
        + PLATFORM_FEE_PCT
        + BINANCE_FEE_PCT
        + PLATFORM_FEE_PCT
    )

    return custos + MIN_NET_EDGE_PCT


def existe_margem_suficiente():

    requerida = margem_necessaria()

    return requerida > 0


# ============================================================
# CAPITAL
# ============================================================

def validar_capital_operacao():

    capital = float(st.session_state.operacao_usdt)

    if st.session_state.binance_real is not True:
        return False, "Binance não conectada: compra bloqueada."

    if capital < MIN_OPERACAO_USDT:
        return False, (
            f"Capital abaixo do mínimo de {formatar_usdt(MIN_OPERACAO_USDT)}"
        )

    saldo_real = float(st.session_state.binance_real_usdt_livre or 0)

    if saldo_real < capital:
        return False, (
            f"USDT disponível na Binance insuficiente: {formatar_usdt(saldo_real)}"
        )

    return True, "Capital real da Binance aprovado"


# ============================================================
# SNAPSHOT
# ============================================================

def salvar_snapshot(
    preco,
    analises,
    consenso,
    ciclo,
    medo_ganancia_valor=None,
    medo_ganancia_classificacao="Indisponível",
    fibonacci=None,
):

    snapshot = {

        "ciclo": ciclo,

        "hora": agora_str(),

        "preco": preco,

        "analises": analises,

        "consenso": consenso,

        "medo_ganancia_valor": medo_ganancia_valor,

        "medo_ganancia_classificacao": medo_ganancia_classificacao,

        "fibonacci": fibonacci,

        "saldo": st.session_state.binance_real_usdt_livre if st.session_state.binance_real is True else None,

        "btc": st.session_state.bot_btc,

        "posicao": st.session_state.posicao_aberta,
    }

    st.session_state.ultimo_snapshot = snapshot
    st.session_state.ultimo_snapshot_hora = agora_str()


# ============================================================
# ORDENS REAIS — BINANCE SPOT
# ============================================================

def obter_exchange_privada():
    """Cria uma instância privada com as credenciais digitadas no painel."""
    if st.session_state.binance_real is not True:
        return None
    api_key = st.session_state.get("binance_api_key", "")
    api_secret = st.session_state.get("binance_api_secret", "")
    return criar_binance_privada(api_key, api_secret)


def atualizar_carteira_real(exchange=None):
    """Atualiza saldo real antes/depois de uma ordem."""
    api_key = st.session_state.get("binance_api_key", "")
    api_secret = st.session_state.get("binance_api_secret", "")
    if not api_key or not api_secret:
        return False
    return ler_binance_real(api_key, api_secret)


def extrair_taxas_detalhadas(order, preco_referencia=0.0):
    """Retorna (taxa_em_BTC, taxa_em_USDT), sem misturar os ativos."""
    fees = order.get("fees") or []
    fee_unica = order.get("fee")
    if fee_unica and not fees:
        fees = [fee_unica]
    info = order.get("info") or {}
    if not fees and info.get("commission") is not None:
        fees = [{"cost": info.get("commission"), "currency": info.get("commissionAsset")}]

    taxa_btc = 0.0
    taxa_usdt = 0.0
    for fee in fees:
        try:
            custo = float(fee.get("cost") or 0)
        except Exception:
            continue
        moeda = str(fee.get("currency") or "").upper()
        if moeda == "BTC":
            taxa_btc += custo
        elif moeda == "USDT":
            taxa_usdt += custo
    return taxa_btc, taxa_usdt


def extrair_taxa_order(order, preco_referencia=0.0):
    """Converte taxas conhecidas para USDT (inclui equivalência de taxa BTC)."""
    taxa_btc, taxa_usdt = extrair_taxas_detalhadas(order, preco_referencia)
    if preco_referencia > 0:
        taxa_usdt += taxa_btc * preco_referencia
    return taxa_usdt


def _lista_taxas(obj):
    """Lista de comissões de uma ordem/trade (fees, fee ou info.commission)."""
    fees = list(obj.get("fees") or [])
    if not fees and obj.get("fee"):
        fees = [obj["fee"]]
    info = obj.get("info") or {}
    if not fees and info.get("commission") is not None:
        fees = [{"cost": info.get("commission"), "currency": info.get("commissionAsset")}]
    return [f for f in fees if f]


def completar_taxas_ordem(exchange, order, order_id, original=None):
    """Garante que a ordem preenchida traga as comissões.

    O fetch_order da Binance NÃO devolve comissões. Sem elas, uma compra com taxa
    em BTC era gravada pelo valor BRUTO: o lote ficava maior que o BTC realmente
    recebido e a venda consumia BTC de outros lotes. Aqui as comissões são
    recuperadas da resposta original da criação da ordem ou dos trades dela."""
    def tem_taxa(o):
        b, u = extrair_taxas_detalhadas(o or {})
        return b > 0 or u > 0

    try:
        if tem_taxa(order):
            return order
        completa = dict(order or {})
        if original and tem_taxa(original):
            completa["fees"] = _lista_taxas(original)
            completa["fee"] = None
            return completa
        fees = []
        try:
            for t in (exchange.fetch_order_trades(order_id, ATIVO) or []):
                fees.extend(_lista_taxas(t))
        except Exception:
            fees = []
        if fees:
            completa["fees"] = fees
            completa["fee"] = None
            return completa
    except Exception:
        pass
    return order


def esperar_ordem_preenchida(exchange, order_id, tentativas=5):
    """Consulta a ordem até obter estado final ou preenchimento disponível."""
    ultima = None
    for _ in range(tentativas):
        try:
            ultima = exchange.fetch_order(order_id, ATIVO)
        except Exception:
            ultima = None
        if ultima:
            status = str(ultima.get("status") or "").lower()
            filled = float(ultima.get("filled") or 0)
            if status in ("closed", "canceled", "rejected", "expired") or filled > 0:
                return ultima
        time.sleep(0.4)
    return ultima


def _telegram_requisicao(token, metodo, parametros=None):
    """Faz uma chamada à Bot API e devolve o JSON, incluindo erros detalhados."""
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    dados = None
    if parametros is not None:
        dados = urllib.parse.urlencode(parametros).encode("utf-8")

    requisicao = urllib.request.Request(
        url,
        data=dados,
        method="POST" if dados is not None else "GET",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    try:
        with urllib.request.urlopen(requisicao, timeout=8) as resposta:
            retorno = resposta.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        corpo = e.read().decode("utf-8", errors="ignore")
        try:
            detalhe = json.loads(corpo)
            descricao = detalhe.get("description") or corpo
        except Exception:
            descricao = corpo or str(e)
        raise RuntimeError(f"HTTP {e.code}: {descricao}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"falha de conexão: {e.reason}") from e

    try:
        resultado = json.loads(retorno)
    except Exception as e:
        raise RuntimeError("Telegram retornou uma resposta inválida.") from e

    if not resultado.get("ok"):
        raise RuntimeError(resultado.get("description") or "Telegram não confirmou a operação.")
    return resultado


def testar_telegram():
    """Valida token com getMe e depois testa o envio para o Chat ID informado."""
    token = str(st.session_state.get("telegram_bot_token", "")).strip()
    chat_id = str(st.session_state.get("telegram_chat_id", "")).strip()

    if not token:
        return False, "Informe o token gerado pelo @BotFather."
    if not chat_id:
        return False, "Informe o Chat ID destinatário."

    # Link/nome do bot não é token. Um token real contém ':'.
    if token.startswith("http://") or token.startswith("https://") or token.startswith("t.me/") or ":" not in token:
        return False, (
            "Esse campo não aceita o link/nome do bot. "
            "Use o TOKEN gerado pelo @BotFather, no formato 123456789:AA..."
        )

    try:
        bot = _telegram_requisicao(token, "getMe").get("result", {})
        nome_bot = bot.get("username") or bot.get("first_name") or "bot"
    except Exception as e:
        return False, f"Token inválido ou recusado pelo Telegram: {e}"

    try:
        _telegram_requisicao(
            token,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    "🟦 Teste da Plataforma Bitcoin Quântica\n"
                    "Telegram conectado com sucesso."
                ),
            },
        )
    except Exception as e:
        erro = str(e)
        if "chat not found" in erro.lower():
            return False, (
                f"Token OK (@{nome_bot}), mas o Chat ID não foi encontrado. "
                "Abra o bot no Telegram, toque em Iniciar/Start e confira o Chat ID."
            )
        if "bot can't initiate conversation" in erro.lower():
            return False, (
                f"Token OK (@{nome_bot}), mas você ainda não iniciou a conversa com o bot. "
                "Abra o bot e toque em Iniciar/Start."
            )
        return False, f"Token OK (@{nome_bot}), mas o envio falhou: {erro}"

    st.session_state.telegram_ultima_mensagem = agora_str()
    return True, f"Telegram OK — @{nome_bot} — mensagem enviada."


def enviar_telegram(mensagem):
    """Envia uma notificação para o Telegram somente quando configurado."""
    if not st.session_state.get("telegram_notificacoes", False):
        return False

    token = str(st.session_state.get("telegram_bot_token", "")).strip()
    chat_id = str(st.session_state.get("telegram_chat_id", "")).strip()

    if not token or not chat_id:
        return False

    try:
        _telegram_requisicao(
            token,
            "sendMessage",
            {"chat_id": chat_id, "text": mensagem},
        )
        st.session_state.telegram_ultima_mensagem = agora_str()
        return True
    except Exception as e:
        # Falha no Telegram nunca bloqueia uma ordem já executada na Binance.
        st.session_state.telegram_ultima_mensagem = f"Erro: {e}"
        return False


def registrar_compra_real(order, consenso, analises):
    filled = float(order.get("filled") or 0)
    average = float(order.get("average") or 0)
    cost = float(order.get("cost") or 0)
    if cost <= 0 and filled > 0 and average > 0:
        cost = filled * average
    if filled <= 0 or cost <= 0:
        return False

    taxa_btc, taxa_usdt = extrair_taxas_detalhadas(order, average)
    filled_liquido = max(0.0, filled - taxa_btc)
    if filled_liquido <= 0:
        st.session_state.binance_real_erro = "Compra sem BTC líquido após descontar a taxa em BTC."
        return False
    custo_contabil = cost + taxa_usdt

    antigo_btc = float(st.session_state.bot_btc or 0)
    antigo_custo = float(st.session_state.bot_custo_usdt or 0)
    novo_btc = antigo_btc + filled_liquido
    novo_custo = antigo_custo + custo_contabil

    st.session_state.bot_btc = novo_btc
    st.session_state.bot_custo_usdt = novo_custo
    st.session_state.bot_preco_medio = novo_custo / novo_btc if novo_btc else 0.0
    st.session_state.preco_medio = st.session_state.bot_preco_medio
    st.session_state.preco_entrada = st.session_state.bot_preco_medio
    st.session_state.posicao_aberta = novo_btc > 0
    st.session_state.capital_total_posicao = novo_custo
    st.session_state.entradas_posicao += 1
    st.session_state.operacoes_executadas += 1
    st.session_state.ultima_compra_epoch = time.time()
    st.session_state.bot_ultima_ordem_id = order.get("id")
    st.session_state.bot_ordens.append(order)

    entrada = {
        "Lote ID": str(order.get("id") or order.get("clientOrderId") or f"PBQ-{int(time.time() * 1000)}"),
        "Hora entrada": agora_str(),
        "Order ID entrada": order.get("id"),
        "BTC": filled_liquido,
        "Preço entrada": average,
        "Valor entrada": cost,
        "Taxa compra": taxa_usdt,
        "Consenso": consenso,
    }
    st.session_state.entradas_abertas.append(entrada)
    st.session_state.snapshot_entrada = {
        "hora": agora_str(),
        "preco": average,
        "consenso": consenso,
        "analises": analises,
    }
    st.session_state.chat_historico.append({
        "hora": agora_str(),
        "autor": "Executor",
        "mensagem": (
            f"COMPRA REAL EXECUTADA | Ordem {order.get('id')} | "
            f"Preço médio {formatar_usdt(average)} | "
            f"Capital {formatar_usdt(cost)} | BTC {filled:.8f}"
        ),
    })

    enviar_telegram(
        "🟢 COMPRA REAL EXECUTADA\n"
        f"Ativo: {ATIVO}\n"
        f"Preço médio: {formatar_usdt(average)}\n"
        f"BTC: {filled:.8f}\n"
        f"Capital: {formatar_usdt(cost)}\n"
        f"Ordem: {order.get('id')}\n"
        f"Consenso: {consenso}"
    )
    return True


def executar_compra_real(preco, consenso, analises):
    if st.session_state.get("ordem_compra_em_andamento", False):
        st.session_state.operacoes_bloqueadas += 1
        return False

    # Compra exige sincronia integral dos três robôs direcionais e aprovação de Risco.
    sinais_compra_alinhados = (
        consenso == "COMPRA"
        and isinstance(analises, dict)
        and all(analises.get(nome, {}).get("sinal") == "COMPRA"
                for nome in ("Técnico", "Fluxo", "Macro"))
        and analises.get("Risco", {}).get("sinal") == "APROVAR"
    )
    if not sinais_compra_alinhados:
        st.session_state.operacoes_bloqueadas += 1
        st.session_state.binance_real_erro = (
            "Compra bloqueada: Técnico, Fluxo e Macro precisam estar em COMPRA, "
            "com Risco em APROVAR e consenso válido da Mesa."
        )
        return False

    if (not st.session_state.get("robo_ligado", False)
            or not st.session_state.get("bot_estado_recuperado", False)
            or not st.session_state.get("bot_custo_validado", False)):
        st.session_state.operacoes_bloqueadas += 1
        return False

    if not EXECUCAO_REAL_HABILITADA or not MODO_REAL_TRADING or st.session_state.binance_real is not True:
        st.session_state.operacoes_bloqueadas += 1
        st.session_state.binance_real_erro = "Execução real não autorizada ou Binance desconectada; nenhuma ordem foi enviada."
        return False

    if time.time() - st.session_state.ultima_compra_epoch < COOLDOWN_SEGUNDOS:
        st.session_state.operacoes_bloqueadas += 1
        return False

    capital = float(st.session_state.operacao_usdt)
    if capital < MIN_OPERACAO_USDT or capital <= 0:
        st.session_state.operacoes_bloqueadas += 1
        return False

    exchange = obter_exchange_privada()
    if exchange is None:
        st.session_state.operacoes_bloqueadas += 1
        return False

    st.session_state.ordem_compra_em_andamento = True

    try:
        exchange.load_markets()
        mercado = exchange.market(ATIVO)
        regras = obter_regras_mercado(exchange)

        valor_posicao = float(st.session_state.bot_btc or 0) * preco
        espaco = float(st.session_state.max_posicao_usdt) - valor_posicao
        if espaco < MIN_OPERACAO_USDT:
            st.session_state.operacoes_bloqueadas += 1
            return False

        capital = min(capital, espaco)
        if capital < regras["min_cost"] or capital < MIN_OPERACAO_USDT:
            st.session_state.operacoes_bloqueadas += 1
            return False

        # Atualiza o saldo imediatamente antes da ordem.
        if not atualizar_carteira_real(exchange):
            st.session_state.operacoes_bloqueadas += 1
            return False

        saldo_usdt = float(st.session_state.binance_real_usdt_livre or 0)
        margem_taxa = capital * BINANCE_FEE_PCT
        if saldo_usdt < capital + margem_taxa:
            st.session_state.operacoes_bloqueadas += 1
            st.session_state.binance_real_erro = (
                f"Saldo USDT insuficiente para ordem real: "
                f"necessário ~{formatar_usdt(capital + margem_taxa)}, "
                f"disponível {formatar_usdt(saldo_usdt)}."
            )
            return False

        # Identificador próprio do robô. Ele ajuda a reconhecer uma ordem
        # feita por esta plataforma depois de reiniciar o computador.
        client_order_id = f"PBQ_{int(time.time() * 1000)}"

        # Binance suporta compra a mercado por valor em moeda de cotação.
        order = exchange.create_order(
            ATIVO,
            "market",
            "buy",
            None,
            None,
            {"quoteOrderQty": capital, "newClientOrderId": client_order_id},
        )

        order_id = order.get("id")
        if not order_id:
            raise RuntimeError("A Binance não retornou o ID da ordem de compra.")

        ordem_criada = order
        ordem_final = esperar_ordem_preenchida(exchange, order_id)
        if ordem_final:
            order = completar_taxas_ordem(exchange, ordem_final, order_id, ordem_criada)

        status = str(order.get("status") or "").lower()
        filled = float(order.get("filled") or 0)
        if filled <= 0 or status in ("canceled", "rejected", "expired"):
            st.session_state.binance_real_erro = (
                f"Ordem {order_id} não foi preenchida. Status: {status or 'desconhecido'}."
            )
            return False

        ok = registrar_compra_real(order, consenso, analises)
        if ok:
            atualizar_carteira_real(exchange)
        return ok

    except ccxt.InsufficientFunds as e:
        st.session_state.binance_real_erro = f"Saldo insuficiente na Binance: {e}"
    except ccxt.InvalidOrder as e:
        st.session_state.binance_real_erro = f"Ordem de compra recusada pela Binance: {e}"
    except ccxt.AuthenticationError as e:
        st.session_state.binance_real = False
        st.session_state.binance_real_erro = f"Autenticação Binance recusada: {e}"
    except ccxt.PermissionDenied as e:
        st.session_state.binance_real_erro = f"API sem permissão para trading: {e}"
    except Exception as e:
        st.session_state.binance_real_erro = f"Falha na compra real: {type(e).__name__}: {e}"
    finally:
        st.session_state.ordem_compra_em_andamento = False
    return False


def executar_venda_real(preco, motivo, lote_id=None):
    if st.session_state.get("ordem_venda_em_andamento", False):
        st.session_state.operacoes_bloqueadas += 1
        return False

    if (not st.session_state.get("robo_ligado", False)
            or not st.session_state.get("bot_estado_recuperado", False)
            or not st.session_state.get("bot_custo_validado", False)):
        st.session_state.operacoes_bloqueadas += 1
        return False

    if not EXECUCAO_REAL_HABILITADA or not MODO_REAL_TRADING or st.session_state.binance_real is not True:
        st.session_state.operacoes_bloqueadas += 1
        st.session_state.binance_real_erro = "Execução real não autorizada; nenhuma ordem foi enviada."
        return False

    # Venda automática só pode ser ordenada pelo Gerente para um lote identificado.
    # Não existe venda consolidada nem liquidação de outros lotes por engano.
    if lote_id is None:
        st.session_state.operacoes_bloqueadas += 1
        st.session_state.binance_real_erro = "Venda bloqueada: é obrigatório identificar o lote PBQ autorizado pelo Gerente."
        return False

    lotes_atuais = st.session_state.entradas_abertas
    lote_alvo = None
    if lote_id is not None:
        lote_alvo = next((
            x for x in lotes_atuais
            if str(x.get("Lote ID") or x.get("Order ID entrada")) == str(lote_id)
        ), None)
        if lote_alvo is None:
            st.session_state.binance_real_erro = f"Lote {lote_id} não encontrado; venda cancelada."
            return False
        btc_bot = float(lote_alvo.get("BTC") or 0)
    else:
        btc_bot = float(st.session_state.bot_btc or 0)
    if btc_bot <= 0:
        return False

    exchange = obter_exchange_privada()
    if exchange is None:
        return False

    st.session_state.ordem_venda_em_andamento = True

    try:
        exchange.load_markets()
        mercado = exchange.market(ATIVO)

        # Revalida a meta com cotação atual imediatamente antes de enviar a ordem.
        ticker_venda = exchange.fetch_ticker(ATIVO)
        preco_confirmado = float(ticker_venda.get("last") or ticker_venda.get("close") or 0)
        if preco_confirmado <= 0:
            st.session_state.binance_real_erro = "Venda pausada: não foi possível confirmar o preço atual na Binance."
            return False
        lucro_confirmado, pct_confirmado = calcular_resultado_liquido_lote(lote_alvo, preco_confirmado)
        if pct_confirmado < MIN_LUCRO_LIQUIDO_VENDA_PCT:
            st.session_state.binance_real_erro = (
                f"Venda do lote {lote_id} aguardando: lucro líquido confirmado "
                f"{pct_confirmado * 100:.2f}%, abaixo da meta de {MIN_LUCRO_LIQUIDO_VENDA_PCT * 100:.1f}%."
            )
            return False
        preco = preco_confirmado
        st.session_state.chat_historico.append({
            "hora": agora_str(), "autor": "Gerente",
            "mensagem": (
                f"AUTORIZAÇÃO DE VENDA: lote {lote_id} atingiu "
                f"{pct_confirmado * 100:.2f}% de lucro líquido. "
                "Ordem direta ao Executor, sem nova reunião; proteções e saldo serão validados."
            ),
        })

        # Venda individual: nunca inclui BTC reservado aos outros lotes.
        quantidade = float(exchange.amount_to_precision(ATIVO, btc_bot))
        min_amount = float((mercado.get("limits", {}).get("amount", {}) or {}).get("min") or 0)
        if quantidade <= 0 or (min_amount and quantidade < min_amount):
            st.session_state.binance_real_erro = (
                "Quantidade BTC do robô abaixo do mínimo permitido pela Binance."
            )
            return False

        if not atualizar_carteira_real(exchange):
            return False

        saldo_btc = float(st.session_state.binance_real_btc_livre or 0)
        reserva_pbq_total = sum(float(x.get("BTC") or 0) for x in (st.session_state.get("entradas_abertas") or []))
        # A carteira Binance é compartilhada, mas o livro PBQ é segregado.
        # Só vendemos se TODO o saldo PBQ contabilizado estiver coberto pelo
        # BTC livre; o excedente da carteira permanece reservado como externo.
        if saldo_btc + 1e-8 < reserva_pbq_total:
            st.session_state.binance_real_erro = (
                f"Venda bloqueada para proteger os outros ativos: PBQ possui "
                f"{reserva_pbq_total:.8f} BTC contabilizados, mas há apenas "
                f"{saldo_btc:.8f} BTC livres na Binance."
            )
            return False
        if quantidade <= 0 or quantidade > saldo_btc + 1e-8:
            st.session_state.binance_real_erro = "BTC livre insuficiente para executar a quantidade integral do lote PBQ."
            return False

        if lote_alvo is not None:
            lote_ref = hashlib.sha1(str(lote_alvo.get("Lote ID") or lote_alvo.get("Order ID entrada")).encode("utf-8")).hexdigest()[:8]
            client_order_id = f"PBQ_{int(time.time() * 1000)}_L{lote_ref}"
        else:
            client_order_id = f"PBQ_{int(time.time() * 1000)}"
        order = exchange.create_order(
            ATIVO,
            "market",
            "sell",
            quantidade,
            None,
            {"newClientOrderId": client_order_id},
        )
        order_id = order.get("id")
        if not order_id:
            raise RuntimeError("A Binance não retornou o ID da ordem de venda.")

        ordem_criada = order
        ordem_final = esperar_ordem_preenchida(exchange, order_id)
        if ordem_final:
            order = completar_taxas_ordem(exchange, ordem_final, order_id, ordem_criada)

        status = str(order.get("status") or "").lower()
        filled = float(order.get("filled") or 0)
        if filled <= 0 or status in ("canceled", "rejected", "expired"):
            st.session_state.binance_real_erro = (
                f"Ordem {order_id} não foi preenchida. Status: {status or 'desconhecido'}."
            )
            return False

        average = float(order.get("average") or preco or 0)
        gross = float(order.get("cost") or 0)
        if gross <= 0 and filled > 0 and average > 0:
            gross = filled * average
        taxa_btc, taxa_usdt = extrair_taxas_detalhadas(order, average)
        btc_consumido = filled + taxa_btc
        taxa = taxa_usdt + (taxa_btc * average)
        preco_efetivo_saida = gross / btc_consumido if btc_consumido > 0 else average
        # A comissão em BTC também sai da carteira e precisa baixar o lote.
        hora_saida = agora_str()
        # Em venda por lote, processa somente o lote que atingiu a meta.
        # Os demais lotes permanecem intactos, mesmo que estejam negativos.
        btc_lote_antes_venda = float(lote_alvo.get("BTC") or 0) if lote_alvo is not None else 0.0
        if lote_alvo is not None:
            lotes_para_fechar = [lote_alvo]
            resultado, linhas_historico = fechar_lotes_com_venda(
                lotes_para_fechar, btc_consumido, preco_efetivo_saida,
                gross, taxa, order_id, hora_saida, motivo,
            )
            # A função auxiliar atualiza a lista de sessão; restauramos a lista
            # completa já com o lote-alvo atualizado e todos os demais preservados.
            st.session_state.entradas_abertas = [
                x for x in lotes_atuais if float(x.get("BTC") or 0) > 1e-12
            ]
            consumido_excedente = max(0.0, btc_consumido - btc_lote_antes_venda)
            if consumido_excedente > 1e-10:
                st.session_state.bot_estado_recuperado = False
                st.session_state.binance_real_erro = (
                    "A taxa em BTC excedeu a reserva do lote selecionado. "
                    "A venda foi registrada, mas a reconciliação foi pausada para proteger os outros lotes."
                )
                st.session_state.chat_historico.append({
                    "hora": agora_str(), "autor": "Risco",
                    "mensagem": st.session_state.binance_real_erro,
                })
        else:
            resultado, linhas_historico = fechar_lotes_com_venda(
                st.session_state.entradas_abertas, btc_consumido,
                preco_efetivo_saida, gross, taxa, order_id, hora_saida, motivo,
            )
        st.session_state.historico_operacoes.extend(linhas_historico)
        st.session_state.historico_operacoes = st.session_state.historico_operacoes[-1000:]
        restante = sum(float(x.get("BTC") or 0) for x in st.session_state.entradas_abertas)

        if resultado >= 0:
            st.session_state.lucro_total += resultado
        else:
            st.session_state.prejuizo_total += abs(resultado)

        st.session_state.operacoes_executadas += 1
        st.session_state.ultima_venda_epoch = time.time()
        st.session_state.bot_ultima_ordem_id = order_id
        st.session_state.bot_ordens.append(order)
        st.session_state.chat_historico.append({
            "hora": agora_str(),
            "autor": "Executor",
            "mensagem": (
                f"VENDA REAL EXECUTADA | Ordem {order_id} | "
                f"Preço médio {formatar_usdt(average)} | BTC {filled:.8f} | "
                f"Resultado realizado {formatar_usdt(resultado)} | Motivo: {motivo}"
            ),
        })

        enviar_telegram(
            "🔴 VENDA REAL EXECUTADA\n"
            f"Ativo: {ATIVO}\n"
            f"Preço médio: {formatar_usdt(average)}\n"
            f"BTC: {filled:.8f}\n"
            f"Valor da venda: {formatar_usdt(gross)}\n"
            f"Resultado realizado: {formatar_usdt(resultado)}\n"
            f"Ordem: {order_id}\n"
            f"Motivo: {motivo}"
        )

        custo_restante = sum(
            float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0)
            for x in st.session_state.entradas_abertas
        )
        st.session_state.bot_btc = restante
        st.session_state.bot_custo_usdt = custo_restante
        st.session_state.bot_preco_medio = custo_restante / restante if restante else 0.0
        st.session_state.preco_medio = st.session_state.bot_preco_medio
        st.session_state.preco_entrada = st.session_state.bot_preco_medio
        st.session_state.capital_total_posicao = custo_restante
        st.session_state.entradas_posicao = len(st.session_state.entradas_abertas)
        st.session_state.posicao_aberta = restante > 1e-12
        if restante <= 1e-12:
            st.session_state.cooldown_ate = time.time() + COOLDOWN_SEGUNDOS

        atualizar_carteira_real(exchange)
        return True

    except ccxt.InsufficientFunds as e:
        st.session_state.binance_real_erro = f"BTC insuficiente para venda real: {e}"
    except ccxt.InvalidOrder as e:
        st.session_state.binance_real_erro = f"Ordem de venda recusada pela Binance: {e}"
    except ccxt.AuthenticationError as e:
        st.session_state.binance_real = False
        st.session_state.binance_real_erro = f"Autenticação Binance recusada: {e}"
    except ccxt.PermissionDenied as e:
        st.session_state.binance_real_erro = f"API sem permissão para trading: {e}"
    except Exception as e:
        st.session_state.binance_real_erro = f"Falha na venda real: {type(e).__name__}: {e}"
    finally:
        st.session_state.ordem_venda_em_andamento = False
    return False


# ============================================================
# IA CENTRAL — OBSERVAÇÃO E ACONSELHAMENTO (SEM EXECUÇÃO DE ORDENS)
# ============================================================

IA_INTERVALO_SEGUNDOS = 60
IA_LOG_PATH = Path(__file__).with_name("historico_ia_host3.jsonl")


def registrar_evento_ia(evento):
    """Registra apenas avaliações da IA; nunca grava chaves ou secrets."""
    try:
        with IA_LOG_PATH.open("a", encoding="utf-8") as arquivo:
            arquivo.write(json.dumps(evento, ensure_ascii=False, default=str) + "\n")
    except Exception as erro:
        st.session_state.ia_erro = f"Não foi possível gravar o histórico da IA: {type(erro).__name__}"


def normalizar_resposta_ia(texto):
    """Converte JSON retornado pela IA em campos previsíveis, sem confiar nele para operar."""
    texto = str(texto or "").strip()
    if texto.startswith("```"):
        texto = re.sub(r"^```(?:json)?\s*|\s*```$", "", texto, flags=re.IGNORECASE).strip()
    try:
        dados = json.loads(texto)
    except Exception:
        dados = {"resumo": texto}
    if not isinstance(dados, dict):
        dados = {"resumo": texto}
    sinal = str(dados.get("sinal", "OBSERVAR")).upper().strip()
    if sinal not in {"COMPRA", "VENDA", "AGUARDAR", "OBSERVAR"}:
        sinal = "OBSERVAR"
    try:
        confianca = float(dados.get("confianca", 0))
    except (TypeError, ValueError):
        confianca = 0.0
    confianca = max(0.0, min(100.0, confianca))
    riscos = dados.get("riscos", [])
    if isinstance(riscos, str):
        riscos = [riscos]
    if not isinstance(riscos, list):
        riscos = []
    return {
        "sinal": sinal,
        "confianca": confianca,
        "resumo": str(dados.get("resumo", dados.get("analise", texto)))[:1800],
        "riscos": [str(x)[:300] for x in riscos[:6]],
        "justificativa": str(dados.get("justificativa", ""))[:1200],
        "hora": agora_str(),
        "ciclo": (st.session_state.get("ultimo_snapshot") or {}).get("ciclo"),
        "preco": (st.session_state.get("ultimo_snapshot") or {}).get("preco"),
    }


def iniciar_analise_ia_em_segundo_plano(forcar=False):
    """Executa análise somente quando o usuário pedir; nunca consulta em ciclo automático."""
    futuro = st.session_state.get("ia_future")

    # Finaliza uma solicitação manual que já estava em andamento.
    if futuro is not None and futuro.done():
        try:
            resultado = futuro.result()
            analise = normalizar_resposta_ia(resultado)
            st.session_state.ia_ultima_analise = analise
            st.session_state.ia_ultima_analise_epoch = time.time()
            st.session_state.ia_status = "Conectada — análise recebida"
            st.session_state.ia_erro = None
            registrar_evento_ia({"tipo": "analise_solicitada", **analise})
        except Exception as erro:
            st.session_state.ia_status = "Consulta indisponível"
            st.session_state.ia_erro = f"{type(erro).__name__}: {str(erro)[:500]}"
        st.session_state.ia_future = None
        futuro = None

    if futuro is not None and not futuro.done():
        st.session_state.ia_status = "Análise solicitada — aguardando resposta"
        return

    # Sem clique explícito, não chama a API. O refresh visual do painel não custa chamadas de IA.
    if not (forcar or st.session_state.get("ia_forcar_analise")):
        return
    st.session_state.ia_forcar_analise = False

    # IA local via Ollama: não requer chave paga de API.
    api_key = ""
    snapshot = st.session_state.get("ultimo_snapshot")
    if not isinstance(snapshot, dict):
        st.session_state.ia_status = "Aguardando primeiro snapshot dos robôs"
        return

    st.session_state.ia_ultima_solicitacao_epoch = time.time()
    st.session_state.ia_status = "Enviando análise solicitada…"
    snapshot_copia = json.loads(json.dumps(snapshot, ensure_ascii=False, default=str))
    modelo = str(st.session_state.get("ia_modelo", "qwen2.5:3b")).strip() or "qwen2.5:3b"
    st.session_state.ia_future = _IA_EXECUTOR.submit(
        consultar_ia, api_key, snapshot_copia, None, modelo, 120
    )


def renderizar_painel_ia():
    st.subheader("🧠 IA Central — análise estratégica")
    status = st.session_state.get("ia_status", "Desativada")
    ultima = st.session_state.get("ia_ultima_analise")
    st.caption(f"Estado: {status} | A IA só consulta a API quando você pede uma análise ou envia uma pergunta no chat.")
    if st.session_state.get("ia_erro"):
        st.warning(f"IA: {st.session_state.ia_erro}")
    if ultima:
        a, b, c = st.columns(3)
        a.metric("Leitura da IA", ultima.get("sinal", "OBSERVAR"))
        b.metric("Confiança declarada", f"{ultima.get('confianca', 0):.0f}%")
        c.metric("Preço no snapshot", formatar_usdt(ultima.get("preco") or 0))
        st.write(ultima.get("resumo", "Sem resumo."))
        riscos = ultima.get("riscos") or []
        if riscos:
            st.markdown("**Riscos apontados pela IA**")
            for risco in riscos:
                st.write(f"- {risco}")
        if ultima.get("justificativa"):
            with st.expander("Justificativa completa da IA"):
                st.write(ultima["justificativa"])
        st.caption(f"Última avaliação: {ultima.get('hora', '—')} | Ciclo: {ultima.get('ciclo', '—')}")
    else:
        st.info("A IA ainda não produziu uma avaliação. Instale/abra o Ollama, baixe o modelo local e ative a IA na barra lateral.")

    # O histórico do Host 3 permanece em arquivo próprio, separado dos demais Hosts.
    try:
        if IA_LOG_PATH.exists():
            linhas = IA_LOG_PATH.read_text(encoding="utf-8").splitlines()[-100:]
            registros = []
            for linha in linhas:
                try:
                    item = json.loads(linha)
                    if item.get("tipo") == "analise_periodica":
                        registros.append({
                            "Hora": item.get("hora", "—"),
                            "Ciclo": item.get("ciclo", "—"),
                            "Sinal IA": item.get("sinal", "OBSERVAR"),
                            "Confiança": item.get("confianca", 0),
                            "Resumo": item.get("resumo", ""),
                        })
                except Exception:
                    continue
            if registros:
                with st.expander("📚 Histórico persistente das avaliações da IA"):
                    st.dataframe(pd.DataFrame(registros[-15:][::-1]), use_container_width=True, hide_index=True)
    except Exception:
        pass

    st.caption("Modo de segurança: a IA observa e aconselha. Ela não envia ordens nem substitui as regras do Gerente, do Risco ou do Executor.")


# ============================================================
# CHAT
# ============================================================

def obter_snapshot_chat():

    snapshot = st.session_state.ultimo_snapshot

    if snapshot is None:
        return None

    return snapshot


def responder_chat(pergunta, destinatario):

    pergunta_lower = pergunta.lower()

    snapshot = obter_snapshot_chat()

    if destinatario == "Todos":
        # Reunião consultiva: especialistas debatem e o Gerente sintetiza.
        # A resposta não possui acesso às funções de execução da Binance.
        if snapshot is None:
            return "Ainda não há snapshot de mercado para iniciar a reunião. Aguarde a primeira leitura dos robôs."
        try:
            modelo = str(st.session_state.get("ia_modelo", "qwen2.5:3b")).strip() or "qwen2.5:3b"
            resposta = consultar_reuniao(snapshot, pergunta, modelo, 120)
            registrar_evento_ia({"tipo": "reuniao_mesa", "hora": agora_str(), "pergunta": pergunta[:500], "resposta": resposta[:8500], "ciclo": snapshot.get("ciclo")})
            return resposta
        except Exception as erro:
            st.session_state.ia_status = "Reunião indisponível"
            st.session_state.ia_erro = f"{type(erro).__name__}: {str(erro)[:500]}"
            return "Não consegui concluir a reunião agora. Confira se o Ollama está aberto e se o modelo está instalado. Detalhe: " + st.session_state.ia_erro

    if destinatario in ("Técnico", "Fluxo", "Macro", "Risco", "Fibonacci", "Gerente"):
        # Conversa individual com Qwen: o robô responde como especialista,
        # usando o snapshot disponível e sem qualquer acesso ao Executor.
        papeis = {
            "Técnico": "Você é o especialista Técnico da mesa BTC/USDT. Converse sobre tendência e indicadores técnicos presentes no contexto.",
            "Fluxo": "Você é o especialista de Fluxo da mesa BTC/USDT. Converse sobre volume e fluxo somente se esses dados estiverem presentes.",
            "Macro": "Você é o especialista Macro da mesa BTC/USDT. Não invente notícias nem dados externos.",
            "Risco": "Você é o especialista de Risco da mesa BTC/USDT. Priorize proteção de capital, divergências e limites.",
            "Fibonacci": "Você é o especialista Fibonacci da mesa BTC/USDT. Use apenas níveis fornecidos no contexto.",
            "Gerente": "Você é o Gerente-Geral da mesa BTC/USDT. Considere os pareceres e dados disponíveis, explique divergências e não autorize ordens.",
        }
        contexto_snapshot = snapshot if isinstance(snapshot, dict) else {}
        prompt_individual = (
            papeis[destinatario] + " Responda em português brasileiro, converse naturalmente, "
            "explique sua opinião e limitações, não invente dados e não envie nem autorize ordens. "
            "Pergunta do usuário: " + str(pergunta)[:1200]
        )
        try:
            modelo = str(st.session_state.get("ia_modelo", "qwen2.5:3b")).strip() or "qwen2.5:3b"
            resposta = consultar_ia("", contexto_snapshot, prompt_individual, modelo, 300)
            registrar_evento_ia({
                "tipo": "chat_especialista", "hora": agora_str(),
                "destinatario": destinatario, "pergunta": pergunta[:500],
                "resposta": str(resposta)[:1800],
                "ciclo": contexto_snapshot.get("ciclo"),
            })
            return str(resposta).strip()[:3000]
        except Exception as erro:
            st.session_state.ia_status = f"{destinatario} indisponível"
            st.session_state.ia_erro = f"{type(erro).__name__}: {str(erro)[:400]}"
            return (
                f"Não consegui consultar {destinatario} agora. Confira o Ollama e tente novamente. "
                f"Detalhe: {st.session_state.ia_erro}"
            )

    if destinatario == "IA Central":
        # A IA Central usa o Ollama local e não precisa de chave de API.
        api_key = ""
        if snapshot is None:
            snapshot = {}
        try:
            resposta_ia = consultar_ia(
                api_key, snapshot, pergunta,
                str(st.session_state.get("ia_modelo", "qwen2.5:3b")).strip() or "qwen2.5:3b", 300
            )
            registrar_evento_ia({"tipo": "pergunta_chat", "hora": agora_str(), "pergunta": pergunta[:500], "resposta": str(resposta_ia)[:1800], "ciclo": snapshot.get("ciclo")})
            return str(resposta_ia).strip()[:3000]
        except Exception as erro:
            st.session_state.ia_status = "Consulta indisponível"
            st.session_state.ia_erro = f"{type(erro).__name__}: {str(erro)[:500]}"
            # Guarda somente a pergunta para permitir uma nova tentativa manual; nunca guarda a chave.
            st.session_state.ia_pergunta_pendente = str(pergunta)[:1200]
            return "Não consegui consultar a IA agora. Sua pergunta ficou guardada para você tentar novamente quando o Ollama local estiver disponível. Use o botão ‘Tentar pergunta pendente novamente’. Detalhe: " + st.session_state.ia_erro

    if snapshot is None:

        return (
            "Ainda estou formando o primeiro snapshot "
            "do mercado. Aguarde alguns segundos."
        )

    preco = snapshot["preco"]

    analises = snapshot["analises"]

    fibonacci = snapshot.get("fibonacci", analises.get("Fibonacci", {}))

    consenso = snapshot["consenso"]

    if destinatario == "Técnico":

        a = analises["Técnico"]

        return (
            f"Técnico: {a['sinal']}. "
            f"{a['motivo']}. "
            f"BTC em {formatar_usdt(preco)}."
        )

    if destinatario == "Fluxo":

        a = analises["Fluxo"]

        return (
            f"Fluxo: {a['sinal']}. "
            f"{a['motivo']}. "
            f"BTC em {formatar_usdt(preco)}."
        )

    if destinatario == "Macro":

        a = analises["Macro"]

        return (
            f"Macro: {a['sinal']}. "
            f"{a['motivo']}. "
            f"BTC em {formatar_usdt(preco)}."
        )

    if destinatario == "Risco":

        a = analises["Risco"]

        return (
            f"Risco: {a['sinal']}. "
            f"{a['motivo']}."
        )

    if destinatario == "Fibonacci":

        nivel = fibonacci.get("nivel_proximo") or "—"
        preco_nivel = fibonacci.get("preco_nivel")
        distancia = fibonacci.get("distancia_pct")
        referencia = formatar_usdt(preco_nivel) if preco_nivel else "—"
        distancia_txt = f"{distancia * 100:.3f}%" if distancia is not None else "—"
        return (
            f"Fibonacci: {fibonacci.get('zona', 'INDEFINIDA')} | "
            f"tendência {fibonacci.get('tendencia', 'Indefinida')} | "
            f"nível {nivel} em {referencia} | distância {distancia_txt}. "
            f"{fibonacci.get('motivo', '')}"
        )

    if "fibonacci" in pergunta_lower or "fib" in pergunta_lower:
        nivel = fibonacci.get("nivel_proximo") or "—"
        preco_nivel = fibonacci.get("preco_nivel")
        referencia = formatar_usdt(preco_nivel) if preco_nivel else "—"
        return (
            f"Gerente/Fibonacci: zona {fibonacci.get('zona', 'INDEFINIDA')}, "
            f"tendência {fibonacci.get('tendencia', 'Indefinida')}, "
            f"nível mais próximo {nivel} em {referencia}. "
            f"{fibonacci.get('motivo', '')}"
        )

    if destinatario == "Gerente":

        return (
            f"Gerente: BTC em {formatar_usdt(preco)}. "
            f"Técnico {analises['Técnico']['sinal']}, "
            f"Fluxo {analises['Fluxo']['sinal']}, "
            f"Macro {analises['Macro']['sinal']}, "
            f"Risco {analises['Risco']['sinal']}. "
            f"Fibonacci {fibonacci.get('zona', '—')} ({fibonacci.get('nivel_proximo') or '—'}). "
            f"Consenso: {consenso}."
        )

    if destinatario == "Executor":

        if st.session_state.posicao_aberta:

            return (
                f"Executor: existe posição aberta com "
                f"{st.session_state.entradas_posicao} entrada(s), "
                f"preço médio de "
                f"{formatar_usdt(st.session_state.preco_medio)}."
            )

        return (
            "Executor: nenhuma posição aberta. "
            "Aguardando uma decisão válida do Gerente."
        )

    if "saldo" in pergunta_lower:

        if st.session_state.binance_real is not True:
            return "Binance não conectada. Saldo real indisponível."

        return (
            f"Saldo USDT disponível na Binance: "
            f"{formatar_usdt(st.session_state.binance_real_usdt_livre)}."
        )

    if "posição" in pergunta_lower or "posicao" in pergunta_lower:

        if not st.session_state.posicao_aberta:

            return "Gerente: estamos sem posição aberta."

        return (
            f"Gerente: posição aberta com "
            f"{st.session_state.entradas_posicao} entrada(s). "
            f"Preço médio "
            f"{formatar_usdt(st.session_state.preco_medio)}."
        )

    if (
        "compramos" in pergunta_lower
        or "comprar" in pergunta_lower
        or "compra" in pergunta_lower
    ):

        return (
            f"Gerente: neste snapshot o consenso é "
            f"{consenso}. A decisão automática só ocorre "
            f"se todas as regras forem satisfeitas."
        )

    return (
        f"Gerente: BTC em {formatar_usdt(preco)}. "
        f"Técnico {analises['Técnico']['sinal']}, "
        f"Fluxo {analises['Fluxo']['sinal']}, "
        f"Macro {analises['Macro']['sinal']}, "
        f"Risco {analises['Risco']['sinal']}. "
        f"Consenso {consenso}."
    )


# ============================================================
# RESULTADO LÍQUIDO POR LOTE (CADA COMPRA TEM SUA PRÓPRIA META)
# ============================================================

def calcular_resultado_liquido_lote(lote, preco_atual):
    """Calcula a meta líquida de um lote sem misturar outras compras."""
    btc = float(lote.get("BTC") or 0)
    custo = float(lote.get("Valor entrada") or 0) + float(lote.get("Taxa compra") or 0)
    if btc <= 0 or custo <= 0 or preco_atual <= 0:
        return 0.0, 0.0
    valor_bruto = btc * float(preco_atual)
    taxa_venda_estimada = valor_bruto * BINANCE_FEE_PCT
    lucro_liquido = valor_bruto - taxa_venda_estimada - custo
    return lucro_liquido, (lucro_liquido / custo if custo else 0.0)


# ============================================================
# RESULTADO LÍQUIDO DA POSIÇÃO CONSOLIDADA (APENAS INFORMATIVO)
# ============================================================

def calcular_resultado_liquido_posicao(preco_atual):
    """Calcula o resultado da posição inteira após a taxa estimada de venda."""
    btc = float(st.session_state.bot_btc or 0)
    custo = float(st.session_state.bot_custo_usdt or 0)

    if btc <= 0 or custo <= 0 or preco_atual <= 0:
        return 0.0, 0.0

    valor_bruto = btc * preco_atual
    taxa_venda_estimada = valor_bruto * BINANCE_FEE_PCT
    valor_liquido = valor_bruto - taxa_venda_estimada
    lucro_liquido = valor_liquido - custo
    percentual = lucro_liquido / custo if custo else 0.0
    return lucro_liquido, percentual


# ============================================================
# CONTROLE DE LOTES / HISTÓRICO DE ENTRADAS E SAÍDAS
# ============================================================

def registrar_lote_aberto(order, consenso="RECUPERADO"):
    """Registra uma compra como lote individual ainda aberto."""
    filled = float(order.get("filled") or order.get("amount") or 0)
    average = float(order.get("average") or order.get("price") or 0)
    cost = float(order.get("cost") or 0)
    if cost <= 0 and filled > 0 and average > 0:
        cost = filled * average
    if filled <= 0 or cost <= 0:
        return None

    taxa = float(order.get("fee_usdt") or extrair_taxa_order(order, average))
    ts = order.get("timestamp")
    try:
        hora = datetime.fromtimestamp(float(ts) / 1000).strftime("%H:%M:%S") if ts else agora_str()
    except Exception:
        hora = agora_str()

    return {
        "Lote ID": str(order.get("id") or order.get("order") or order.get("clientOrderId") or f"PBQ-{int(ts or time.time() * 1000)}"),
        "Hora entrada": hora,
        "Order ID entrada": order.get("id") or order.get("order"),
        "BTC": filled,
        "Preço entrada": average,
        "Valor entrada": cost,
        "Taxa compra": taxa,
        "_timestamp_ms": float(ts or 0),
        "Consenso": consenso,
    }


def fechar_lotes_com_venda(lotes, filled, average, gross, taxa_venda, order_id, hora_saida, motivo):
    """Baixa os lotes FIFO e cria o histórico detalhado da realização."""
    restante = float(filled or 0)
    total_resultado = 0.0
    historico = []

    for lote in list(lotes):
        if restante <= 1e-12:
            break
        lote_btc = float(lote.get("BTC") or 0)
        if lote_btc <= 0:
            continue

        usado = min(lote_btc, restante)
        proporcao = usado / lote_btc
        entrada_valor = float(lote.get("Valor entrada") or 0) * proporcao
        taxa_compra = float(lote.get("Taxa compra") or 0) * proporcao
        saida_valor = float(gross or 0) * (usado / filled) if filled > 0 else 0.0
        taxa_saida = float(taxa_venda or 0) * (usado / filled) if filled > 0 else 0.0
        custo_total = entrada_valor + taxa_compra
        resultado = saida_valor - taxa_saida - custo_total
        total_resultado += resultado

        historico.append({
            "Hora entrada": lote.get("Hora entrada", "—"),
            "Valor entrada": entrada_valor,
            "Preço entrada": float(lote.get("Preço entrada") or 0),
            "BTC": usado,
            "Hora saída": hora_saida,
            "Valor saída": saida_valor,
            "Preço saída": float(average or 0),
            "Taxas": taxa_compra + taxa_saida,
            "Resultado líquido": resultado,
            "Order compra": lote.get("Order ID entrada"),
            "Order venda": order_id,
            "Motivo": motivo,
        })

        taxa_compra_original = float(lote.get("Taxa compra") or 0)
        lote["BTC"] = lote_btc - usado
        lote["Valor entrada"] = max(0.0, float(lote.get("Valor entrada") or 0) * (1.0 - proporcao))
        lote["Taxa compra"] = max(0.0, taxa_compra_original * (1.0 - proporcao))
        restante -= usado

    st.session_state.entradas_abertas = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
    return total_resultado, historico


# ============================================================
# LIVRO CONTÁBIL PBQ PERSISTENTE — SNAPSHOT + EVENTOS INCREMENTAIS
# ============================================================

LIVRO_PBQ_PATH = Path(__file__).with_name("livro_contabil_pbq.json")
LIVRO_PBQ_VERSAO = 1


def salvar_livro_pbq():
    """Persiste apenas o estado contábil; nunca grava API keys ou secrets."""
    campos = (
        "entradas_abertas", "historico_operacoes", "bot_btc", "bot_custo_usdt",
        "bot_preco_medio", "preco_medio", "preco_entrada", "capital_total_posicao",
        "posicao_aberta", "entradas_posicao", "bot_btc_externo",
        "bot_entradas_externas", "bot_ordens_reconstruidas", "bot_pbq_ordens_encontradas",
        "bot_livro_ultimo_timestamp", "bot_livro_trade_ids", "bot_livro_ordem_clientes",
        "lucro_total", "prejuizo_total", "bot_ajustes_reserva",
        "bot_compensacoes_poeira", "bot_poeira_retirada",
    )
    dados = {k: st.session_state.get(k) for k in campos}
    payload = {"versao": LIVRO_PBQ_VERSAO, "ativo": ATIVO, "atualizado_em": agora_str(), "estado": dados}
    temporario = LIVRO_PBQ_PATH.with_suffix(".json.tmp")
    try:
        temporario.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
        temporario.replace(LIVRO_PBQ_PATH)
        return True
    except Exception as erro:
        st.session_state.bot_recuperacao_diagnostico = (
            f"Livro PBQ não pôde ser salvo: {type(erro).__name__}: {erro}. "
            "A execução permanece protegida até confirmar a persistência."
        )
        st.session_state.bot_custo_validado = False
        st.session_state.bot_estado_recuperado = False
        return False


def carregar_livro_pbq():
    """Carrega snapshot local validando versão e ativo; credenciais não fazem parte dele."""
    if not LIVRO_PBQ_PATH.exists():
        return False
    try:
        payload = json.loads(LIVRO_PBQ_PATH.read_text(encoding="utf-8"))
        if payload.get("versao") != LIVRO_PBQ_VERSAO or payload.get("ativo") != ATIVO:
            raise ValueError("versão do livro ou ativo incompatível")
        estado = payload.get("estado") or {}
        obrigatorios = ("entradas_abertas", "historico_operacoes", "bot_livro_trade_ids")
        if any(k not in estado for k in obrigatorios):
            raise ValueError("livro incompleto")
        for chave, valor in estado.items():
            st.session_state[chave] = valor
        st.session_state.bot_livro_carregado = True
        return True
    except Exception as erro:
        st.session_state.bot_livro_carregado = True
        st.session_state.bot_estado_recuperado = False
        st.session_state.bot_custo_validado = False
        st.session_state.bot_recuperacao_diagnostico = (
            f"Livro PBQ local inválido: {type(erro).__name__}: {erro}. "
            "Reconstrução completa e auditoria necessárias; novas ordens bloqueadas."
        )
        return False


def _sincronizar_livro_pbq_incremental(exchange):
    """Aplica somente trades ainda não vistos desde o último checkpoint persistido."""
    vistos = set(str(x) for x in (st.session_state.get("bot_livro_trade_ids") or []))
    ultimo = int(st.session_state.get("bot_livro_ultimo_timestamp") or 0)
    desde = max(0, ultimo - 120000) if ultimo else None  # janela sobreposta contra atraso da API
    ordens = exchange.fetch_orders(ATIVO, desde, 1000) or []
    trades = exchange.fetch_my_trades(ATIVO, since=desde, limit=1000) or []
    ordens_por_id = {}
    clientes = dict(st.session_state.get("bot_livro_ordem_clientes") or {})
    for ordem in ordens:
        oid = str(ordem.get("id") or ordem.get("order") or "")
        if not oid:
            continue
        info = ordem.get("info") or {}
        cid = str(ordem.get("clientOrderId") or info.get("clientOrderId") or info.get("origClientOrderId") or "")
        ordens_por_id[oid] = ordem
        if cid:
            clientes[oid] = cid
    novos = []
    ids_novos = []
    for trade in trades:
        tid = str(trade.get("id") or (trade.get("info") or {}).get("id") or "")
        if not tid or tid in vistos:
            continue
        oid = str(trade.get("order") or (trade.get("info") or {}).get("orderId") or "")
        ordem = ordens_por_id.get(oid) or {}
        if not ordem and oid:
            try:
                ordem = exchange.fetch_order(oid, ATIVO) or {}
            except Exception:
                ordem = {}
        info_ordem = ordem.get("info") or {}
        cid = clientes.get(oid) or str(ordem.get("clientOrderId") or info_ordem.get("clientOrderId") or info_ordem.get("origClientOrderId") or "")
        if not cid:
            # Não classifica uma execução sem conseguir provar se pertence ao PBQ.
            raise RuntimeError(f"Trade {tid} / ordem {oid} sem clientOrderId verificável")
        item = dict(trade)
        item["_order_id"] = oid
        item["_client_order_id"] = cid
        novos.append(item)
        ids_novos.append(tid)

    # Agrupa fills da mesma ordem para preservar um PBQ por ordem de compra.
    grupos = {}
    for trade in novos:
        grupos.setdefault((trade["_order_id"], trade["_client_order_id"]), []).append(trade)
    lotes = [dict(x) for x in (st.session_state.get("entradas_abertas") or [])]
    historico = list(st.session_state.get("historico_operacoes") or [])
    externos = list(st.session_state.get("bot_entradas_externas") or [])
    btc_externo = float(st.session_state.get("bot_btc_externo") or 0.0)
    ordens_reconstruidas = list(st.session_state.get("bot_ordens_reconstruidas") or [])
    maior_ts = ultimo

    for (oid, cid), fills in sorted(grupos.items(), key=lambda kv: min(int(x.get("timestamp") or 0) for x in kv[1])):
        lado = str(fills[0].get("side") or "").lower()
        qtd_bruta = custo = taxa_btc = taxa_usdt = 0.0
        ts = min(int(x.get("timestamp") or 0) for x in fills)
        for trade in fills:
            qtd = float(trade.get("amount") or 0)
            preco = float(trade.get("price") or 0)
            custo_trade = float(trade.get("cost") or (qtd * preco))
            fee_btc, fee_usdt = extrair_taxas_detalhadas(trade, preco)
            qtd_bruta += qtd
            custo += custo_trade
            taxa_btc += fee_btc
            taxa_usdt += fee_usdt
        if ts > maior_ts:
            maior_ts = ts
        if lado == "buy":
            qtd_liquida = max(0.0, qtd_bruta - taxa_btc)
            if cid.startswith("PBQ_"):
                existente = next((x for x in lotes if str(x.get("Order ID entrada")) == oid), None)
                if existente:
                    pares = [
                        (str(f.get("id") or (f.get("info") or {}).get("id") or ""), f)
                        for f in fills
                    ]
                    if "_trade_ids" not in existente:
                        # Lote criado pela compra ao vivo: ele já contém a ordem inteira.
                        # NÃO soma de novo (isso duplicava o lote e travava a reserva);
                        # apenas registra que esses fills já estão incluídos.
                        existente["_trade_ids"] = [i for i, _ in pares if i]
                    else:
                        # Lote já controlado por fill: soma somente fills ainda não incluídos
                        # (preenchimento parcial que chegou numa sincronização posterior).
                        conhecidos = set(str(i) for i in existente["_trade_ids"])
                        adicionais = [(i, f) for i, f in pares if i and i not in conhecidos]
                        if adicionais:
                            add_btc = add_custo = add_taxa_usdt = 0.0
                            for _i, f in adicionais:
                                q = float(f.get("amount") or 0)
                                pr = float(f.get("price") or 0)
                                c = float(f.get("cost") or (q * pr))
                                fb, fu = extrair_taxas_detalhadas(f, pr)
                                add_btc += max(0.0, q - fb)
                                add_custo += c
                                add_taxa_usdt += fu
                            anterior = float(existente.get("BTC") or 0)
                            custo_ant = float(existente.get("Valor entrada") or 0)
                            taxa_ant = float(existente.get("Taxa compra") or 0)
                            novo_btc = anterior + add_btc
                            existente["BTC"] = novo_btc
                            existente["Valor entrada"] = custo_ant + add_custo
                            existente["Taxa compra"] = taxa_ant + add_taxa_usdt
                            existente["Preço entrada"] = (custo_ant + add_custo) / novo_btc if novo_btc else 0
                            existente["_trade_ids"] = sorted(conhecidos | {i for i, _ in adicionais})
                else:
                    lote = registrar_lote_aberto({
                        "id": oid, "amount": qtd_liquida,
                        "price": custo / qtd_bruta if qtd_bruta else 0,
                        "cost": custo, "fee_usdt": taxa_usdt, "timestamp": ts,
                    }, "PBQ NOVO — SINCRONIZADO")
                    if lote:
                        lote["_timestamp_ms"] = ts
                        lote["_trade_ids"] = [
                            str(f.get("id") or (f.get("info") or {}).get("id") or "")
                            for f in fills
                            if f.get("id") or (f.get("info") or {}).get("id")
                        ]
                        lotes.append(lote)
            else:
                if qtd_liquida > 0:
                    externos.append({"id": f"BINANCE_MANUAL_{oid}", "tipo": "Compra externa Spot", "timestamp": ts, "btc": qtd_liquida})
                    btc_externo += qtd_liquida
        elif lado == "sell":
            qtd_vendida = qtd_bruta + taxa_btc
            taxa_saida_usdt = taxa_usdt + (taxa_btc * (custo / qtd_bruta if qtd_bruta else 0))
            preco_medio = custo / qtd_bruta if qtd_bruta else 0
            if cid.startswith("PBQ_"):
                ref = re.search(r"_L([0-9a-f]{8})$", cid)
                alvo = None
                if ref:
                    alvo = next((x for x in lotes if hashlib.sha1(str(x.get("Lote ID") or x.get("Order ID entrada")).encode("utf-8")).hexdigest()[:8] == ref.group(1)), None)
                selecionados = [alvo] if alvo else list(lotes)
                disponivel = sum(float(x.get("BTC") or 0) for x in selecionados)
                if qtd_vendida > disponivel + 1e-10:
                    raise RuntimeError(f"Venda PBQ {oid} excede os lotes identificados ({qtd_vendida:.8f} > {disponivel:.8f} BTC)")
                st.session_state.entradas_abertas = lotes
                _, linhas = fechar_lotes_com_venda(
                    selecionados, qtd_vendida, preco_medio, custo, taxa_saida_usdt,
                    oid, datetime.fromtimestamp(ts / 1000).strftime("%H:%M:%S"),
                    "SINCRONIZADO INCREMENTALMENTE DA BINANCE",
                )
                historico.extend(linhas)
                lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
            else:
                # Venda manual só consome saldo externo. Nunca reduz um PBQ automaticamente.
                if qtd_vendida > btc_externo + 1e-10:
                    raise RuntimeError(f"Venda externa {oid} excede o BTC externo registrado; PBQs preservados e execução bloqueada")
                btc_externo = max(0.0, btc_externo - qtd_vendida)
                restante = qtd_vendida
                for entrada in externos:
                    saldo = float(entrada.get("btc_restante", entrada.get("btc", 0)) or 0)
                    uso = min(saldo, restante)
                    entrada["btc_restante"] = saldo - uso
                    restante -= uso
                    if restante <= 1e-12:
                        break
        ordens_reconstruidas.append({"id": oid, "clientOrderId": cid, "side": lado, "amount": qtd_bruta, "cost": custo, "timestamp": ts})

    # Atualiza os totais derivados do livro ativo.
    lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
    btc_pbq = sum(float(x.get("BTC") or 0) for x in lotes)
    custo_pbq = sum(float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0) for x in lotes)
    saldo_real = float(st.session_state.get("binance_real_btc") or 0)
    saldo_livre = float(st.session_state.get("binance_real_btc_livre") or 0)
    # Falta minúscula de reserva: compensa pela poeira (nunca por lote vendável).
    lotes, _comp_poeira, _det_poeira = compensar_falta_com_poeira(lotes, saldo_livre)
    if _comp_poeira > 0:
        registrar_compensacao_poeira(_comp_poeira, _det_poeira, saldo_livre)
        btc_pbq = sum(float(x.get("BTC") or 0) for x in lotes)
        custo_pbq = sum(float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0) for x in lotes)
    contabilizado = btc_pbq + btc_externo
    diferenca = contabilizado - saldo_real
    # Não exigimos que o livro PBQ explique todo o patrimônio da carteira.
    # O que precisa ser comprovado é que o saldo livre cobre integralmente
    # os lotes PBQ; BTC excedente pode ser externo e fica fora das operações.
    compativel = btc_pbq <= saldo_livre + 1e-8
    st.session_state.entradas_abertas = lotes
    st.session_state.historico_operacoes = historico[-1000:]
    st.session_state.bot_btc = btc_pbq
    st.session_state.bot_custo_usdt = custo_pbq
    st.session_state.bot_preco_medio = custo_pbq / btc_pbq if btc_pbq else 0.0
    st.session_state.preco_medio = st.session_state.bot_preco_medio
    st.session_state.preco_entrada = st.session_state.bot_preco_medio
    st.session_state.capital_total_posicao = custo_pbq
    st.session_state.posicao_aberta = btc_pbq > 1e-12
    st.session_state.entradas_posicao = len(lotes)
    st.session_state.bot_btc_externo = btc_externo
    st.session_state.bot_entradas_externas = externos
    st.session_state.bot_ordens_reconstruidas = ordens_reconstruidas
    st.session_state.lucro_total = sum(float(x.get("Resultado líquido") or 0) for x in historico if float(x.get("Resultado líquido") or 0) > 0)
    st.session_state.prejuizo_total = sum(abs(float(x.get("Resultado líquido") or 0)) for x in historico if float(x.get("Resultado líquido") or 0) < 0)
    st.session_state.bot_livro_trade_ids = list(vistos.union(ids_novos))[-5000:]
    st.session_state.bot_livro_ordem_clientes = clientes
    st.session_state.bot_livro_ultimo_timestamp = maior_ts
    st.session_state.bot_estado_recuperado = compativel
    st.session_state.bot_custo_validado = compativel and len(ordens_reconstruidas) > 0
    st.session_state.bot_recuperacao_hora = agora_str()
    st.session_state.bot_recuperacao_diagnostico = (
        f"LIVRO PBQ SINCRONIZADO — {len(lotes)} lote(s) ativo(s), {btc_pbq:.8f} BTC PBQ; "
        f"BTC externo conhecido: {btc_externo:.8f}; Binance: {saldo_real:.8f} BTC total / "
        f"{saldo_livre:.8f} BTC livre; novos fills: {len(ids_novos)}; "
        f"diferença contábil total (informativa): {diferenca:+.8f} BTC. "
        + ("RESERVA PBQ COBERTA: o BTC livre cobre todos os lotes PBQ; excedentes permanecem protegidos como externos/não atribuídos. Gerente, Risco e validação individual do lote continuam obrigatórios." if compativel else "RESERVA PBQ NÃO COBERTA: BTC livre inferior ao total dos lotes PBQ; operações bloqueadas para proteger o patrimônio.")
    )
    # Persiste o livro após cada sincronização para não duplicar fills após uma queda.
    # Diferença externa não bloqueia: somente reserva PBQ maior que BTC livre bloqueia.
    salvar_livro_pbq()
    return compativel


def ajustar_reserva_pbq_confirmado():
    """Ajuste MANUAL e auditável da pequena falta de reserva dos lotes PBQ.

    Só é chamado pelo botão do painel, depois de confirmação explícita. Reduz o
    BTC dos lotes (do mais antigo ao mais novo) sem alterar o custo pago, grava
    o ajuste no livro e revalida a reserva. Nunca roda sozinho."""
    lotes = [dict(x) for x in (st.session_state.get("entradas_abertas") or [])]
    btc_pbq = sum(float(x.get("BTC") or 0) for x in lotes)
    livre = float(st.session_state.get("binance_real_btc_livre") or 0)
    falta = btc_pbq - livre
    if falta <= 1e-8:
        return False, "Não há falta de reserva para ajustar."
    if falta > AJUSTE_RESERVA_MAX_BTC + 1e-12:
        return False, (
            f"A falta de {falta:.8f} BTC é maior que o limite de ajuste "
            f"({AJUSTE_RESERVA_MAX_BTC:.8f} BTC). Investigue a causa antes de ajustar."
        )

    restante = falta
    detalhes = []
    for lote in lotes:
        if restante <= 1e-12:
            break
        btc = float(lote.get("BTC") or 0)
        if btc <= 0:
            continue
        uso = min(btc, restante)
        lote["BTC"] = btc - uso
        restante -= uso
        detalhes.append({"lote": str(lote.get("Lote ID") or lote.get("Order ID entrada") or ""), "btc": uso})

    lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
    novo_btc = sum(float(x.get("BTC") or 0) for x in lotes)
    custo = sum(float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0) for x in lotes)
    registro = {
        "hora": agora_str(), "falta_btc": falta, "btc_livre": livre,
        "lotes": detalhes, "origem": "confirmado pelo usuário no painel",
    }
    st.session_state.entradas_abertas = lotes
    st.session_state.bot_ajustes_reserva = (list(st.session_state.get("bot_ajustes_reserva") or []) + [registro])[-100:]
    st.session_state.bot_btc = novo_btc
    st.session_state.bot_custo_usdt = custo
    st.session_state.bot_preco_medio = custo / novo_btc if novo_btc else 0.0
    st.session_state.preco_medio = st.session_state.bot_preco_medio
    st.session_state.preco_entrada = st.session_state.bot_preco_medio
    st.session_state.capital_total_posicao = custo
    st.session_state.posicao_aberta = novo_btc > 1e-12
    st.session_state.entradas_posicao = len(lotes)
    compativel = novo_btc <= livre + 1e-8
    st.session_state.bot_estado_recuperado = compativel
    st.session_state.bot_custo_validado = compativel and len(st.session_state.get("bot_ordens_reconstruidas") or []) > 0
    st.session_state.bot_recuperacao_hora = agora_str()
    st.session_state.bot_recuperacao_diagnostico = (
        f"AJUSTE DE RESERVA PBQ CONFIRMADO — {falta:.8f} BTC retirados dos lotes; "
        f"lotes PBQ agora {novo_btc:.8f} BTC contra {livre:.8f} BTC livres na Binance. "
        + ("RESERVA PBQ COBERTA." if compativel else "RESERVA PBQ AINDA NÃO COBERTA.")
    )
    st.session_state.chat_historico.append({
        "hora": agora_str(), "autor": "Risco",
        "mensagem": f"Ajuste manual de reserva PBQ aplicado: {falta:.8f} BTC (confirmado pelo usuário).",
    })
    if not salvar_livro_pbq():
        return False, "Ajuste aplicado, mas o livro não pôde ser salvo; operações seguem bloqueadas."
    return compativel, st.session_state.bot_recuperacao_diagnostico


MAX_COMPENSACOES_POEIRA_DIA = 3


def compensar_falta_com_poeira(lotes, livre):
    """Compensa uma falta MINÚSCULA de reserva usando somente a poeira.

    Poeira = lotes com menos BTC que o mínimo vendável da Binance (resíduos de vendas).
    Só compensa quando a falta é menor que 1 passo mínimo (0,00001 BTC), cabe inteira na
    poeira existente e não passou do limite diário. Nunca reduz um lote vendável.
    Retorna (lotes_novos, btc_compensado, detalhes). Se não puder, não altera nada."""
    lotes = [dict(x) for x in lotes]
    total = sum(float(x.get("BTC") or 0) for x in lotes)
    falta = total - float(livre or 0)
    if falta <= 1e-8 or falta >= BINANCE_MIN_BTC_VENDA:
        return lotes, 0.0, []
    hoje = time.strftime("%Y-%m-%d")
    de_hoje = [x for x in (st.session_state.get("bot_compensacoes_poeira") or []) if x.get("data") == hoje]
    if len(de_hoje) >= MAX_COMPENSACOES_POEIRA_DIA:
        return lotes, 0.0, []
    poeira = [x for x in lotes if 0 < float(x.get("BTC") or 0) < BINANCE_MIN_BTC_VENDA - 1e-12]
    if falta > sum(float(x.get("BTC") or 0) for x in poeira) + 1e-12:
        return lotes, 0.0, []
    restante = falta
    detalhes = []
    for lote in poeira:
        if restante <= 1e-12:
            break
        btc = float(lote.get("BTC") or 0)
        uso = min(btc, restante)
        lote["BTC"] = btc - uso
        restante -= uso
        detalhes.append({"lote": str(lote.get("Lote ID") or lote.get("Order ID entrada") or ""), "btc": uso})
    lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
    return lotes, falta, detalhes


def registrar_compensacao_poeira(compensado, detalhes, livre):
    """Grava no livro e no chat a compensação automática (é um aviso, não um bloqueio)."""
    registro = {
        "hora": agora_str(), "data": time.strftime("%Y-%m-%d"),
        "falta_btc": compensado, "btc_livre": livre, "lotes": detalhes,
    }
    st.session_state.bot_compensacoes_poeira = (
        list(st.session_state.get("bot_compensacoes_poeira") or []) + [registro]
    )[-100:]
    st.session_state.chat_historico.append({
        "hora": agora_str(), "autor": "Risco",
        "mensagem": (
            f"Compensação automática pela poeira: {compensado:.8f} BTC (aviso, não bloqueio). "
            "Se isso aparecer com frequência, investigue a causa."
        ),
    })


def retirar_poeira_do_livro_confirmado():
    """Tira os resíduos (poeira) do livro, depois de confirmação do usuário.

    Use quando for converter/enviar essa poeira para fora: o Host deixa de reservá-la, então
    a reserva não trava. O BTC continua na carteira como saldo externo, fora das operações."""
    lotes = [dict(x) for x in (st.session_state.get("entradas_abertas") or [])]
    poeira = [x for x in lotes if 0 < float(x.get("BTC") or 0) < BINANCE_MIN_BTC_VENDA - 1e-12]
    if not poeira:
        return False, "Não há poeira para retirar do livro."
    ids = {id(x) for x in poeira}
    restantes = [x for x in lotes if id(x) not in ids]
    btc_p = sum(float(x.get("BTC") or 0) for x in poeira)
    custo_p = sum(float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0) for x in poeira)
    registro = {
        "hora": agora_str(), "data": time.strftime("%Y-%m-%d"), "btc": btc_p, "custo_usdt": custo_p,
        "lotes": [str(x.get("Lote ID") or x.get("Order ID entrada") or "") for x in poeira],
        "origem": "confirmado pelo usuário no painel",
    }
    livre = float(st.session_state.get("binance_real_btc_livre") or 0)
    novo_btc = sum(float(x.get("BTC") or 0) for x in restantes)
    custo = sum(float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0) for x in restantes)
    st.session_state.entradas_abertas = restantes
    st.session_state.bot_poeira_retirada = (list(st.session_state.get("bot_poeira_retirada") or []) + [registro])[-100:]
    st.session_state.bot_btc = novo_btc
    st.session_state.bot_custo_usdt = custo
    st.session_state.bot_preco_medio = custo / novo_btc if novo_btc else 0.0
    st.session_state.preco_medio = st.session_state.bot_preco_medio
    st.session_state.preco_entrada = st.session_state.bot_preco_medio
    st.session_state.capital_total_posicao = custo
    st.session_state.posicao_aberta = novo_btc > 1e-12
    st.session_state.entradas_posicao = len(restantes)
    compativel = novo_btc <= livre + 1e-8
    st.session_state.bot_estado_recuperado = compativel
    st.session_state.bot_custo_validado = compativel and len(st.session_state.get("bot_ordens_reconstruidas") or []) > 0
    st.session_state.chat_historico.append({
        "hora": agora_str(), "autor": "Risco",
        "mensagem": f"Poeira de {btc_p:.8f} BTC retirada do livro (confirmado pelo usuário).",
    })
    if not salvar_livro_pbq():
        return False, "Poeira retirada em memória, mas o livro não pôde ser salvo; operações seguem bloqueadas."
    return True, f"Poeira de {btc_p:.8f} BTC retirada do livro. Ela continua na carteira como saldo externo."


def motivo_nao_comprar(consenso, preco):
    """Uma frase explicando o que impede uma NOVA compra agora; None se nada impede."""
    ss = st.session_state
    if not ss.get("robo_ligado", False):
        return "Robôs desligados: ligue 'Robôs ligados' na barra lateral."
    if not EXECUCAO_REAL_HABILITADA or not MODO_REAL_TRADING:
        return "Execução real desabilitada no código."
    if ss.get("binance_real") is not True:
        return "Binance não conectada."
    if not ss.get("bot_estado_recuperado") or not ss.get("bot_custo_validado"):
        return "Operações bloqueadas: reserva PBQ não validada (veja o aviso de Recuperação do robô)."
    if ss.get("ordem_compra_em_andamento"):
        return "Há uma ordem de compra em andamento."
    if consenso != "COMPRA":
        return f"Gerente em {consenso}: ainda sem consenso de compra."
    if ss.get("posicao_aberta") and preco and ss.get("preco_medio"):
        variacao = preco / ss.preco_medio - 1
        limite = float(ss.get("protecao_extrema_pct", STOP_LOSS_EMERGENCIA_PCT * 100)) / 100.0
        if limite < 1.0 and variacao <= -limite:
            return (
                f"Proteção extrema ativa: posição em {variacao * 100:+.1f}% (limite -{limite * 100:.0f}%); "
                "novas compras pausadas. Ajuste na barra lateral."
            )
        espaco = float(ss.max_posicao_usdt) - float(ss.bot_btc) * preco
        if espaco < MIN_OPERACAO_USDT:
            return f"Sem espaço na posição: ${max(espaco, 0):.2f} livres no limite de ${float(ss.max_posicao_usdt):.0f}."
    restante = COOLDOWN_SEGUNDOS - (time.time() - float(ss.get("ultima_compra_epoch") or 0))
    if restante > 0:
        return f"Intervalo entre compras: aguarde {int(restante)} s."
    if float(ss.get("binance_real_usdt_livre") or 0) < float(ss.get("operacao_usdt") or 0):
        return f"USDT disponível insuficiente: ${float(ss.get('binance_real_usdt_livre') or 0):.2f}."
    return None


# ============================================================
# RECUPERAÇÃO DA POSIÇÃO REAL APÓS REINÍCIO/QUEDA DE ENERGIA
# ============================================================

def recuperar_posicao_real():
    """Mantém o livro PBQ e sincroniza somente os fills novos após a carga inicial."""
    if st.session_state.get("binance_real") is not True:
        return

    exchange_privada = obter_exchange_privada()
    if exchange_privada is None:
        return

    try:
        exchange_privada.load_markets()
        if st.session_state.get("bot_livro_carregado", False):
            _sincronizar_livro_pbq_incremental(exchange_privada)
            return
        if not st.session_state.get("bot_livro_carregado", False):
            existe_livro = carregar_livro_pbq()
            if existe_livro:
                try:
                    _sincronizar_livro_pbq_incremental(exchange_privada)
                except Exception as erro_incremental:
                    st.session_state.bot_estado_recuperado = False
                    st.session_state.bot_custo_validado = False
                    st.session_state.bot_recuperacao_diagnostico = (
                        f"Sincronização incremental não confirmada: {type(erro_incremental).__name__}: {erro_incremental}. "
                        "PBQs preservados no livro; novas ordens bloqueadas até auditoria."
                    )
                return

        # A lista de trades da Binance nem sempre traz o clientOrderId.
        # Por isso a recuperação começa pelo histórico de ORDENS, onde o
        # identificador PBQ_ da plataforma fica associado à ordem original.
        ordens_pbq = []
        try:
            ordens = exchange_privada.fetch_orders(ATIVO, None, 1000)
        except Exception as erro_ordens:
            raise RuntimeError(f"Não foi possível consultar o histórico de ordens da Binance: {erro_ordens}") from erro_ordens
        ordens_por_id_completa = {}
        ordens_externas = []

        for ordem in ordens or []:
            info = ordem.get("info") or {}
            client_id = (
                ordem.get("clientOrderId")
                or info.get("clientOrderId")
                or info.get("origClientOrderId")
                or ""
            )
            oid_atual = str(ordem.get("id") or ordem.get("order") or "")
            if oid_atual:
                ordens_por_id_completa[oid_atual] = ordem
            if not str(client_id).startswith("PBQ_"):
                status_ext = str(ordem.get("status") or info.get("status") or "").lower()
                filled_ext = float(ordem.get("filled") or info.get("executedQty") or 0)
                if filled_ext > 0 and status_ext not in ("canceled", "rejected", "expired"):
                    ordem_ext = dict(ordem)
                    ordem_ext["clientOrderId"] = client_id
                    ordens_externas.append(ordem_ext)
                continue

            status = str(ordem.get("status") or info.get("status") or "").lower()
            filled = float(ordem.get("filled") or info.get("executedQty") or 0)
            if status in ("canceled", "rejected", "expired") and filled <= 0:
                continue
            if filled <= 0:
                continue

            item = dict(ordem)
            item["clientOrderId"] = client_id
            item["filled"] = filled
            item["_pbq_status"] = status
            ordens_pbq.append(item)

        # Complementa os dados de cada ordem com os trades reais dela.
        # Isso recupera custo médio e taxas mesmo depois de reinício.
        trades_pbq = []
        try:
            trades_pbq = exchange_privada.fetch_my_trades(ATIVO, limit=1000) or []
        except Exception as erro_trades:
            raise RuntimeError(f"Não foi possível consultar os fills da Binance: {erro_trades}") from erro_trades

        trades_por_ordem = {}
        for trade in trades_pbq:
            info = trade.get("info") or {}
            order_id = str(trade.get("order") or info.get("orderId") or "")
            if not order_id:
                continue
            trades_por_ordem.setdefault(order_id, []).append(trade)

        entradas_externas_dinamicas = []
        saidas_externas_dinamicas = []
        for ordem_ext in ordens_externas:
            oid_ext = str(ordem_ext.get("id") or ordem_ext.get("order") or "")
            lado_ext = str(ordem_ext.get("side") or "").lower()
            fills_ext = trades_por_ordem.get(oid_ext, [])
            if not fills_ext:
                continue
            bruto_ext = taxa_btc_ext = 0.0
            ts_ext = ordem_ext.get("timestamp") or 0
            for fill_ext in fills_ext:
                bruto_ext += float(fill_ext.get("amount") or 0)
                fee_btc_ext, _ = extrair_taxas_detalhadas(fill_ext, float(fill_ext.get("price") or 0))
                taxa_btc_ext += fee_btc_ext
                if fill_ext.get("timestamp") and (not ts_ext or fill_ext.get("timestamp") < ts_ext):
                    ts_ext = fill_ext.get("timestamp")
            if lado_ext == "buy":
                liquido_ext = max(0.0, bruto_ext - taxa_btc_ext)
                if liquido_ext > 0:
                    entradas_externas_dinamicas.append({"id": f"BINANCE_MANUAL_{oid_ext}", "tipo": "Compra externa Spot", "timestamp": ts_ext, "btc": liquido_ext})
            elif lado_ext == "sell":
                saidas_externas_dinamicas.append({"id": f"BINANCE_MANUAL_VENDA_{oid_ext}", "tipo": "Venda externa Spot", "timestamp": ts_ext, "btc": bruto_ext + taxa_btc_ext, "somente_externo": True})

        agregadas = []
        ids_vistos = set()
        for ordem in ordens_pbq:
            order_id = str(ordem.get("id") or ordem.get("order") or "")
            if not order_id or order_id in ids_vistos:
                continue
            ids_vistos.add(order_id)

            info = ordem.get("info") or {}
            lado = str(ordem.get("side") or info.get("side") or "").lower()
            trades = trades_por_ordem.get(order_id, [])

            quantidade_bruta = 0.0
            quantidade = 0.0
            custo = 0.0
            taxa_usdt = 0.0
            taxa_btc_total = 0.0
            timestamp = ordem.get("timestamp") or info.get("time")

            for trade in trades:
                qtd = float(trade.get("amount") or 0)
                preco_trade = float(trade.get("price") or 0)
                custo_trade = float(trade.get("cost") or 0)
                if custo_trade <= 0 and qtd > 0 and preco_trade > 0:
                    custo_trade = qtd * preco_trade
                taxa_btc_trade, taxa_usdt_trade = extrair_taxas_detalhadas(trade, preco_trade)
                quantidade_bruta += qtd
                taxa_btc_total += taxa_btc_trade
                # Na compra, a taxa em BTC reduz o que efetivamente entrou.
                # Na venda, ela aumenta o BTC consumido pela liquidação.
                if lado == "buy":
                    quantidade += max(0.0, qtd - taxa_btc_trade)
                    taxa_usdt += taxa_usdt_trade
                else:
                    quantidade += qtd + taxa_btc_trade
                    taxa_usdt += taxa_usdt_trade + (taxa_btc_trade * preco_trade)
                custo += custo_trade
                if trade.get("timestamp") and (not timestamp or trade.get("timestamp") < timestamp):
                    timestamp = trade.get("timestamp")

            if quantidade <= 0:
                quantidade_bruta = float(ordem.get("filled") or info.get("executedQty") or 0)
                preco_fallback = float(ordem.get("average") or ordem.get("price") or 0)
                taxa_btc_ordem, taxa_usdt_ordem = extrair_taxas_detalhadas(ordem, preco_fallback)
                taxa_btc_total = taxa_btc_ordem
                quantidade = (max(0.0, quantidade_bruta - taxa_btc_ordem)
                              if lado == "buy" else quantidade_bruta + taxa_btc_ordem)
                taxa_usdt = taxa_usdt_ordem
                if lado == "sell":
                    taxa_usdt += taxa_btc_ordem * preco_fallback
            if custo <= 0:
                custo = float(ordem.get("cost") or 0)
            if custo <= 0:
                preco_ordem = float(ordem.get("average") or ordem.get("price") or 0)
                custo = quantidade_bruta * preco_ordem if quantidade_bruta > 0 else quantidade * preco_ordem
            if quantidade <= 0 or custo <= 0:
                continue

            agregadas.append({
                "id": ordem.get("id") or order_id,
                "clientOrderId": ordem.get("clientOrderId"),
                "side": lado,
                "amount": quantidade,
                "cost": custo,
                "fee_usdt": taxa_usdt,
                "fee_btc": taxa_btc_total,
                "timestamp": timestamp,
            })

        agregadas.sort(key=lambda x: x.get("timestamp") or 0)
        compras = [x for x in agregadas if x.get("side") == "buy"]
        vendas = [x for x in agregadas if x.get("side") == "sell"]

        lotes = []
        historico = []

        for compra in compras:
            avg = compra["cost"] / compra["amount"] if compra["amount"] else 0.0
            lote = registrar_lote_aberto({
                "id": compra.get("id"),
                "amount": compra.get("amount"),
                "price": avg,
                "cost": compra.get("cost"),
                "fee_usdt": compra.get("fee_usdt"),
                "timestamp": compra.get("timestamp"),
            }, "RECUPERADO PBQ")
            if lote:
                lotes.append(lote)

        for venda in vendas:
            filled = float(venda.get("amount") or 0)
            gross = float(venda.get("cost") or 0)
            average = gross / filled if filled else 0.0
            taxa = float(venda.get("fee_usdt") or 0)
            try:
                hora_saida = datetime.fromtimestamp(float(venda.get("timestamp")) / 1000).strftime("%H:%M:%S")
            except Exception:
                hora_saida = agora_str()

            # Vendas novas carregam uma referência curta ao lote no clientOrderId.
            # Isso preserva a independência das compras após reiniciar o Host 3.
            client_id_venda = str(venda.get("clientOrderId") or "")
            match_lote = re.search(r"_L([0-9a-f]{8})$", client_id_venda)
            lote_especifico = None
            if match_lote:
                referencia = match_lote.group(1)
                lote_especifico = next((
                    lote for lote in lotes
                    if hashlib.sha1(str(lote.get("Lote ID") or lote.get("Order ID entrada")).encode("utf-8")).hexdigest()[:8] == referencia
                ), None)

            if lote_especifico is not None:
                resultado, linhas = fechar_lotes_com_venda(
                    [lote_especifico], filled, average, gross, taxa,
                    venda.get("id"), hora_saida, "RECUPERADO DA BINANCE — LOTE IDENTIFICADO",
                )
                lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
            else:
                # Compatibilidade com vendas antigas sem referência de lote: FIFO.
                resultado, linhas = fechar_lotes_com_venda(
                    lotes, filled, average, gross, taxa,
                    venda.get("id"), hora_saida, "RECUPERADO DA BINANCE — FIFO LEGADO",
                )
            historico.extend(linhas)

        # Aplica débitos externos do cartão Binance sem classificá-los como
        # vendas PBQ. A baixa é feita nos lotes anteriores ao pagamento, FIFO,
        # preservando o custo proporcional restante e sem inventar preço de venda.
        saidas_btc_aplicadas = 0.0
        btc_externo_consumido = 0.0
        saida_btc_nao_coberta_total = 0.0
        entradas_externas = [dict(x) for x in ENTRADAS_EXTERNAS_CONFIRMADAS] + entradas_externas_dinamicas
        for entrada_ext in entradas_externas:
            if not entrada_ext.get("timestamp") and entrada_ext.get("data"):
                try:
                    entrada_ext["timestamp"] = datetime.strptime(
                        entrada_ext["data"], "%d/%m/%Y %H:%M"
                    ).timestamp() * 1000
                except Exception:
                    entrada_ext["timestamp"] = 0
            entrada_ext["btc_restante"] = float(entrada_ext.get("btc") or 0)
        btc_externo_bruto = sum(float(x.get("btc") or 0) for x in entradas_externas)
        movimentos_externos = [dict(x) for x in SAIDAS_EXTERNAS_CONFIRMADAS] + saidas_externas_dinamicas
        for movimento in sorted(movimentos_externos, key=lambda x: x.get("timestamp") or 0):
            debito_btc = float(movimento.get("btc") or 0)
            if debito_btc <= 0:
                continue
            restante_debito = debito_btc
            if not movimento.get("somente_externo"):
                for lote in lotes:
                    if restante_debito <= 1e-12:
                        break
                    # Não permite que um pagamento antigo consuma compras PBQ futuras.
                    if float(lote.get("_timestamp_ms") or 0) > float(movimento.get("timestamp") or 0):
                        continue
                    lote_btc = float(lote.get("BTC") or 0)
                    if lote_btc <= 1e-12:
                        continue
                    usado = min(lote_btc, restante_debito)
                    proporcao = usado / lote_btc
                    lote["BTC"] = max(0.0, lote_btc - usado)
                    lote["Valor entrada"] = max(
                        0.0, float(lote.get("Valor entrada") or 0) * (1.0 - proporcao)
                    )
                    lote["Taxa compra"] = max(
                        0.0, float(lote.get("Taxa compra") or 0) * (1.0 - proporcao)
                    )
                    restante_debito -= usado
                    saidas_btc_aplicadas += usado
            # Só pode consumir entradas externas que já existiam na data do débito.
            consumo_entrada_externa = 0.0
            ts_movimento = float(movimento.get("timestamp") or 0)
            for entrada_ext in sorted(entradas_externas, key=lambda x: float(x.get("timestamp") or 0)):
                ts_entrada = float(entrada_ext.get("timestamp") or 0)
                if ts_movimento and ts_entrada and ts_entrada > ts_movimento:
                    continue
                saldo_entrada = float(entrada_ext.get("btc_restante") or 0)
                if saldo_entrada <= 1e-12 or restante_debito <= 1e-12:
                    continue
                usado_ext = min(saldo_entrada, restante_debito)
                entrada_ext["btc_restante"] = saldo_entrada - usado_ext
                restante_debito -= usado_ext
                consumo_entrada_externa += usado_ext
            btc_externo_consumido += consumo_entrada_externa
            nao_coberto = max(0.0, restante_debito)
            saida_btc_nao_coberta_total += nao_coberto
            movimento["btc_aplicado_em_lotes_pbq"] = debito_btc - restante_debito
            movimento["btc_consumido_de_entradas_externas"] = consumo_entrada_externa
            movimento["btc_sem_origem_identificada"] = nao_coberto

        lotes = [x for x in lotes if float(x.get("BTC") or 0) > 1e-12]
        btc_bot = sum(float(x.get("BTC") or 0) for x in lotes)
        custo_restante = sum(
            float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0)
            for x in lotes
        )

        # O livro PBQ não precisa explicar o saldo total da carteira.
        # Ele precisa provar os lotes próprios e confirmar que o BTC livre
        # cobre integralmente a reserva PBQ. O excedente fica externo/não atribuído.
        btc_livre_real = float(st.session_state.get("binance_real_btc_livre") or 0)
        btc_total_real = float(st.session_state.get("binance_real_btc") or 0)
        lotes, _comp_poeira, _det_poeira = compensar_falta_com_poeira(lotes, btc_livre_real)
        if _comp_poeira > 0:
            registrar_compensacao_poeira(_comp_poeira, _det_poeira, btc_livre_real)
            btc_bot = sum(float(x.get("BTC") or 0) for x in lotes)
            custo_restante = sum(
                float(x.get("Valor entrada") or 0) + float(x.get("Taxa compra") or 0)
                for x in lotes
            )
        tolerancia_btc = 0.00000001
        btc_externo = max(0.0, sum(float(x.get("btc_restante") or 0) for x in entradas_externas))
        btc_contabilizado = btc_bot + btc_externo
        st.session_state.bot_movimentacoes_externas = movimentos_externos
        # A reconciliação operacional PBQ valida apenas a reserva dos lotes
        # próprios contra o BTC livre. Diferenças externas, conversões e débitos
        # que não pertencem ao PBQ não podem invalidar lotes PBQ comprovados.
        # A proteção contra venda de patrimônio externo é aplicada no executor,
        # que só pode vender quantidades PBQ reservadas e cobertas.
        saldo_compativel = btc_bot <= btc_livre_real + tolerancia_btc
        # O custo dos lotes PBQ vem das próprias ordens PBQ comprovadas.
        # O custo das conversões externas não participa da rentabilidade PBQ.
        # A única condição para liberar a contabilização é a soma de quantidades
        # bater com o saldo real da Binance dentro da tolerância.
        st.session_state.bot_btc_externo = btc_externo
        st.session_state.bot_entradas_externas = entradas_externas
        st.session_state.bot_custo_validado = bool(saldo_compativel and len(agregadas) > 0)

        st.session_state.entradas_abertas = lotes
        st.session_state.historico_operacoes = historico[-1000:]
        st.session_state.bot_btc = btc_bot
        st.session_state.bot_custo_usdt = custo_restante
        st.session_state.bot_preco_medio = custo_restante / btc_bot if btc_bot > 0 else 0.0
        st.session_state.preco_medio = st.session_state.bot_preco_medio
        st.session_state.preco_entrada = st.session_state.bot_preco_medio
        st.session_state.capital_total_posicao = custo_restante
        st.session_state.posicao_aberta = btc_bot > 0
        st.session_state.entradas_posicao = len(lotes)
        st.session_state.bot_ordens_reconstruidas = agregadas
        st.session_state.bot_pbq_ordens_encontradas = len(agregadas)
        st.session_state.bot_estado_recuperado = saldo_compativel
        st.session_state.bot_recuperacao_hora = agora_str()
        # O checkpoint inicial só é aceito quando a API não atingiu o limite
        # de paginação (1000). Saldo excedente externo não invalida os lotes PBQ;
        # saldo livre insuficiente ou débito sem origem continuam bloqueando.
        if len(ordens or []) < 1000 and len(trades_pbq or []) < 1000:
            todos_ts = [int(x.get("timestamp") or 0) for x in (trades_pbq or [])]
            todos_ts.extend(int(x.get("timestamp") or 0) for x in (ordens or []))
            st.session_state.bot_livro_ultimo_timestamp = max(todos_ts or [int(time.time() * 1000)])
            st.session_state.bot_livro_trade_ids = [str(x.get("id") or (x.get("info") or {}).get("id")) for x in (trades_pbq or []) if x.get("id") or (x.get("info") or {}).get("id")][-5000:]
            st.session_state.bot_livro_ordem_clientes = {
                str(x.get("id") or x.get("order")): str(x.get("clientOrderId") or (x.get("info") or {}).get("clientOrderId") or (x.get("info") or {}).get("origClientOrderId") or "")
                for x in (ordens or []) if x.get("id") or x.get("order")
            }
            st.session_state.bot_livro_carregado = True
            salvar_livro_pbq()
        else:
            st.session_state.bot_livro_carregado = False
            st.session_state.bot_custo_validado = False
            st.session_state.bot_estado_recuperado = False
            st.session_state.bot_recuperacao_diagnostico += " API atingiu o limite de 1000 registros; checkpoint incremental não foi aceito."
        st.session_state.lucro_total = sum(float(x.get("Resultado líquido") or 0) for x in historico if float(x.get("Resultado líquido") or 0) > 0)
        st.session_state.prejuizo_total = sum(abs(float(x.get("Resultado líquido") or 0)) for x in historico if float(x.get("Resultado líquido") or 0) < 0)

        ordens_compra_pbq = len(compras)
        ordens_venda_pbq = len(vendas)
        taxas_usdt_recuperadas = sum(float(x.get("fee_usdt") or 0) for x in agregadas)
        taxas_btc_recuperadas = sum(float(x.get("fee_btc") or 0) for x in agregadas)
        diferenca_btc = btc_contabilizado - btc_total_real

        if saldo_compativel:
            st.session_state.bot_recuperacao_diagnostico = (
                f"RECONCILIAÇÃO PBQ CONFIRMADA — {btc_bot:.8f} BTC em {len(lotes)} lote(s) próprios, "
                f"integralmente cobertos pelo saldo livre. BTC externo identificado: {btc_externo:.8f}. "
                f"Binance: {btc_total_real:.8f} BTC total, {btc_livre_real:.8f} BTC livre. "
                f"Histórico PBQ: {len(agregadas)} ordens ({ordens_compra_pbq} compras / {ordens_venda_pbq} vendas). "
                f"Taxas recuperadas: {taxas_usdt_recuperadas:.8f} USDT + {taxas_btc_recuperadas:.8f} BTC. "
                f"Diferença entre livro total e carteira (informativa, não atribuída ao PBQ): {diferenca_btc:+.8f} BTC. "
                "Taxas em BTC descontadas das compras e contabilizadas nas saídas. "
                f"Saída externa do cartão aplicada: {saidas_btc_aplicadas:.8f} BTC em lotes PBQ; "
                f"{btc_externo_consumido:.8f} BTC abatidos das entradas externas. "
                f"Débito BTC sem origem coberta: {saida_btc_nao_coberta_total:.8f} BTC. "
                "A saída do cartão não foi registrada como venda nem gerou lucro/prejuízo PBQ. "
                "Entradas externas permanecem fora do preço médio e da meta dos lotes PBQ. "
                "Saldo excedente não é capital dos robôs e permanece protegido. Recuperação PBQ concluída; validações do Gerente, Risco e saldo por lote continuam ativas."
            )
        elif not saldo_compativel:
            st.session_state.bot_recuperacao_diagnostico = (
                f"RECONCILIAÇÃO PENDENTE — PBQ: {btc_bot:.8f} BTC + entradas externas: "
                f"{btc_externo:.8f} BTC = {btc_contabilizado:.8f} BTC; Binance: "
                f"{btc_total_real:.8f} BTC total ({btc_livre_real:.8f} livre). "
                f"Diferença: {diferenca_btc:+.8f} BTC. Histórico PBQ: {len(agregadas)} ordens "
                f"({ordens_compra_pbq} compras / {ordens_venda_pbq} vendas); taxas encontradas: "
                f"{taxas_usdt_recuperadas:.8f} USDT + {taxas_btc_recuperadas:.8f} BTC. "
                f"BLOQUEIO DE SEGURANÇA: BTC livre abaixo da reserva PBQ. Faltam {max(0.0, btc_bot - btc_livre_real):.8f} BTC para cobrir todos os lotes próprios. "
                "Diferenças externas e saldo excedente não precisam ser explicados e não bloqueiam a recuperação. "
                "A validação de cada lote e as aprovações do Gerente e Risco continuam obrigatórias."
            )
        else:
            st.session_state.bot_recuperacao_diagnostico = (
                f"Nenhuma posição PBQ aberta encontrada. Binance: {btc_total_real:.8f} BTC; "
                f"entradas externas confirmadas: {btc_externo:.8f} BTC. "
                "Verifique se há BTC de outras origens antes de liberar operações."
            )
    except Exception as e:
        st.session_state.bot_estado_recuperado = False
        st.session_state.bot_custo_validado = False
        st.session_state.bot_livro_carregado = False
        st.session_state.bot_recuperacao_diagnostico = (
            f"Recuperação pendente: {type(e).__name__}: {e}. Novas ordens ficam bloqueadas até confirmar a posição real."
        )


# ============================================================
# CICLO AUTOMÁTICO
# ============================================================

def executar_ciclo_automatico(exchange):

    agora = time.time()

    if (
        agora
        - st.session_state.ultimo_ciclo_epoch
        < REFRESH_SEGUNDOS
    ):
        return

    st.session_state.ultimo_ciclo_epoch = agora

    # Os robôs continuam analisando o BTC mesmo desligados.
    # Quando desligados, nenhuma compra ou venda real é enviada.

    try:

        ticker = obter_ticker(exchange)

        preco = float(
            ticker.get("last")
            or ticker.get("close")
        )

        df = obter_candles(exchange)

        df = calcular_indicadores(df)

        tecnico = robo_tecnico(df)
        fluxo = robo_fluxo(df)
        macro = robo_macro(df)
        risco = robo_risco(df)
        fibonacci = calcular_fibonacci(df)

        analises = {

            "Técnico": tecnico,
            "Fluxo": fluxo,
            "Macro": macro,
            "Risco": risco,
            "Fibonacci": fibonacci,
        }

        consenso_bruto = obter_consenso(analises)
        medo_valor, medo_classificacao = obter_medo_ganancia()
        consenso_sentimento, motivo_sentimento = aplicar_filtro_medo_ganancia(
            consenso_bruto, analises, medo_valor
        )
        consenso, motivo_fibonacci = aplicar_filtro_fibonacci(
            consenso_sentimento, fibonacci
        )

        st.session_state.medo_ganancia_valor = medo_valor
        st.session_state.medo_ganancia_classificacao = medo_classificacao

        st.session_state.ciclos += 1

        if consenso in ["COMPRA", "VENDA"]:
            st.session_state.oportunidades += 1
            if consenso == "COMPRA":
                st.session_state.oportunidades_compra += 1
            elif consenso == "VENDA":
                st.session_state.oportunidades_venda += 1

        salvar_snapshot(
            preco,
            analises,
            consenso,
            st.session_state.ciclos,
            medo_valor,
            medo_classificacao,
            fibonacci,
        )

        st.session_state.historico_decisoes.append({

            "Hora": agora_str(),

            "Ciclo": st.session_state.ciclos,

            "Preço": preco,

            "Técnico": tecnico["sinal"],

            "Fluxo": fluxo["sinal"],

            "Macro": macro["sinal"],

            "Risco": risco["sinal"],

            "Fibonacci": fibonacci.get("nivel_proximo") or "—",
            "Zona Fibonacci": fibonacci.get("zona", "—"),

            "Consenso bruto": consenso_bruto,
            "Medo & Ganância": medo_valor if medo_valor is not None else "—",
            "Sentimento": medo_classificacao,
            "Consenso": consenso,
            "Filtro sentimento": motivo_sentimento,
            "Filtro Fibonacci": motivo_fibonacci,
        })

        # Mantém apenas os últimos 1000 ciclos
        if len(st.session_state.historico_decisoes) > 1000:

            st.session_state.historico_decisoes = (
                st.session_state.historico_decisoes[-1000:]
            )

        # ====================================================
        # AUTORIZAÇÃO DE EXECUÇÃO REAL
        # ====================================================
        # A análise continua sempre. Compra/venda real só é permitida
        # quando o usuário liga explicitamente "Robôs ligados".
        if not st.session_state.robo_ligado:
            return

        # Execução real habilitada nesta versão. O envio continua condicionado
        # à autorização explícita no painel e às validações operacionais abaixo.
        if not EXECUCAO_REAL_HABILITADA or not MODO_REAL_TRADING:
            return

        # Após reinício/queda de energia, não envia nova ordem enquanto
        # a posição real da Binance não tiver sido reconciliada.
        if not st.session_state.get("bot_estado_recuperado", False):
            return

        if not st.session_state.get("bot_custo_validado", False):
            return

        # ====================================================
        # POSIÇÃO ABERTA
        # ====================================================

        if st.session_state.posicao_aberta:

            preco_medio = (
                st.session_state.preco_medio
            )

            variacao = (
                preco / preco_medio
                - 1
            )

            # Cada compra tem sua própria meta líquida. Uma compra antiga
            # negativa não impede a venda de um lote mais recente que já atingiu +3%.
            lotes_alvo_atingido = []
            diagnostico_lotes = []
            for lote in list(st.session_state.entradas_abertas):
                # Resíduo abaixo do mínimo da Binance continua reservado, mas não é
                # negociável e não pode travar a venda dos demais lotes.
                if float(lote.get("BTC") or 0) < BINANCE_MIN_BTC_VENDA - 1e-12:
                    continue
                lucro_lote, pct_lote = calcular_resultado_liquido_lote(lote, preco)
                lote_id_atual = str(lote.get("Lote ID") or lote.get("Order ID entrada") or "")
                diagnostico_lotes.append((lote_id_atual, pct_lote))
                if pct_lote >= MIN_LUCRO_LIQUIDO_VENDA_PCT:
                    lotes_alvo_atingido.append((lote, lucro_lote, pct_lote, lote_id_atual))

            if lotes_alvo_atingido:
                # Executa apenas um lote por ciclo; os demais continuam registrados.
                lote, lucro_lote, pct_lote, lote_id_atual = lotes_alvo_atingido[0]
                executar_venda_real(
                    preco,
                    f"LOTE {lote_id_atual}: realização de +{pct_lote * 100:.2f}% líquido",
                    lote_id=lote_id_atual,
                )
                return

            # Sinal VENDA não liquida lotes abaixo da meta individual.
            if consenso == "VENDA":
                pior = min((pct for _, pct in diagnostico_lotes), default=0.0)
                melhor = max((pct for _, pct in diagnostico_lotes), default=0.0)
                st.session_state.chat_historico.append({
                    "hora": agora_str(),
                    "autor": "Gerente",
                    "mensagem": (
                        f"VENDA não executada: nenhum lote atingiu +{MIN_LUCRO_LIQUIDO_VENDA_PCT * 100:.1f}% líquido. "
                        f"Faixa atual por lote: {pior * 100:+.2f}% a {melhor * 100:+.2f}%. "
                        "Cada compra continua sendo acompanhada separadamente."
                    ),
                })
                return

            lucro_liquido, lucro_liquido_pct = calcular_resultado_liquido_posicao(preco)

            # Stop loss antigo não é usado como saída normal. Em uma queda
            # excepcional, apenas registra a condição para não transformar
            # volatilidade comum em prejuízo realizado.
            _limite_protecao = float(
                st.session_state.get("protecao_extrema_pct", STOP_LOSS_EMERGENCIA_PCT * 100)
            ) / 100.0
            if _limite_protecao < 1.0 and variacao <= -_limite_protecao:
                st.session_state.chat_historico.append({
                    "hora": agora_str(),
                    "autor": "Gerente",
                    "mensagem": (
                        f"ALERTA: posição em {variacao * 100:+.2f}% (proteção extrema em -{_limite_protecao * 100:.0f}%). "
                        "Novas compras pausadas; não há venda no prejuízo (estratégia de acumulação). "
                        "Para continuar comprando em queda, ajuste a proteção na barra lateral."
                    ),
                })

                return

            # Permite nova entrada
            # enquanto houver espaço na posição.

            valor_posicao = (
                st.session_state.bot_btc
                * preco
            )

            espaco = (
                st.session_state.max_posicao_usdt
                - valor_posicao
            )

            if (
                consenso == "COMPRA"
                and not st.session_state.get("ordem_compra_em_andamento", False)
                and espaco >= MIN_OPERACAO_USDT
                and time.time() - st.session_state.ultima_compra_epoch >= COOLDOWN_SEGUNDOS
            ):

                capital_ok, _ = validar_capital_operacao()

                if capital_ok and existe_margem_suficiente():

                    executar_compra_real(preco, consenso, analises)

            return

        # ====================================================
        # SEM POSIÇÃO
        # ====================================================

        if time.time() < st.session_state.cooldown_ate:

            return

        if consenso != "COMPRA":

            return

        capital_ok, motivo = validar_capital_operacao()

        if not capital_ok:

            st.session_state.operacoes_bloqueadas += 1

            return

        if not existe_margem_suficiente():

            st.session_state.operacoes_bloqueadas += 1

            return

        if not st.session_state.get("ordem_compra_em_andamento", False):
            executar_compra_real(preco, consenso, analises)

    except Exception as e:

        st.warning(
            f"Erro no ciclo automático: {e}"
        )


# ============================================================
# CONEXÃO BINANCE PÚBLICA
# ============================================================

try:

    binance_publica = criar_binance_publica()

except Exception as e:

    st.error(
        f"Erro conectando à Binance pública: {e}"
    )

    st.stop()


# ============================================================
# BINANCE REAL — CREDENCIAIS NO PAINEL
# ============================================================

st.subheader("🔑 Conectar carteira Binance")
st.caption(
    f"CCXT {ccxt.__version__} — Digite as credenciais abaixo. Elas ficam somente na sessão atual do painel "
    "e não são gravadas no código. Para operar de verdade, a chave precisa ter "
    "Spot Trading habilitado e Withdrawals/retiradas desabilitadas."
)

cred1, cred2 = st.columns(2)

with cred1:
    st.text_input(
        "API Key",
        type="password",
        key="binance_api_key_input",
        placeholder="Cole aqui sua API Key",
    )

with cred2:
    st.text_input(
        "API Secret",
        type="password",
        key="binance_api_secret_input",
        placeholder="Cole aqui seu API Secret",
    )

# Mantém as credenciais digitadas na sessão, inclusive após o autorefresh.
api_key_digitada = st.session_state.get("binance_api_key_input", "").strip()
api_secret_digitado = st.session_state.get("binance_api_secret_input", "").strip()

# Um único botão centralizado: a conexão real já faz a validação completa da API.
col_esq, col_btn, col_dir = st.columns([1, 2, 1])
with col_btn:
    conectar = st.button(
        "🔐 Conectar Binance",
        use_container_width=True,
        type="primary",
    )

# Diagnóstico visual sem revelar nenhum segredo.
st.caption(
    f"API Key: {'✅ preenchida' if api_key_digitada else '❌ vazia'}  |  "
    f"API Secret: {'✅ preenchida' if api_secret_digitado else '❌ vazia'}"
)

# Processa a tentativa ANTES de desenhar o indicador.
if conectar:
    if not api_key_digitada or not api_secret_digitado:
        st.session_state.binance_real = False
        st.session_state.binance_real_erro = "Informe a API Key e o API Secret."
    else:
        st.session_state.binance_api_key = api_key_digitada
        st.session_state.binance_api_secret = api_secret_digitado
        st.session_state.binance_real_epoch = time.time()
        ler_binance_real(api_key_digitada, api_secret_digitado, preservar_conexao=False)

# Indicador visual: só fica VERDE depois que a API foi realmente
# autenticada e a carteira foi lida com sucesso.
if st.session_state.get("binance_real") is True:
    st.markdown(
        """
        <div style="background:#16a34a;color:white;padding:12px 16px;
                    border-radius:10px;text-align:center;font-weight:700;
                    margin:8px 0 12px 0;">
            🟢 BINANCE CONECTADA — CARTEIRA LIDA COM SUCESSO
        </div>
        """,
        unsafe_allow_html=True,
    )
else:
    st.markdown(
        """
        <div style="background:#6b7280;color:white;padding:12px 16px;
                    border-radius:10px;text-align:center;font-weight:700;
                    margin:8px 0 12px 0;">
            ⚪ BINANCE NÃO CONECTADA
        </div>
        """,
        unsafe_allow_html=True,
    )

if st.session_state.get("binance_real_erro"):
    st.error(
        "❌ Binance: " + str(st.session_state.binance_real_erro)
    )

if st.session_state.get("binance_real_diagnostico"):
    st.info(
        "🔎 Diagnóstico: " + str(st.session_state.binance_real_diagnostico)
    )

if st.session_state.get("bot_recuperacao_diagnostico"):
    st.info(
        "🔄 Recuperação do robô: " + str(st.session_state.bot_recuperacao_diagnostico)
    )

_comp_ui = st.session_state.get("bot_compensacoes_poeira") or []
if _comp_ui:
    st.caption(
        f"🧹 Compensações automáticas pela poeira: {len(_comp_ui)} "
        f"(última: {float(_comp_ui[-1].get('falta_btc') or 0):.8f} BTC às {_comp_ui[-1].get('hora')}). "
        "É um aviso, não um bloqueio. Se aparecerem com frequência, investigue a causa."
    )

if MOVIMENTOS_EXTERNOS_ERRO:
    st.warning(
        "movimentos_externos_locais.json foi IGNORADO por erro de leitura: "
        + MOVIMENTOS_EXTERNOS_ERRO
        + " Corrija o arquivo; sem ele, débitos externos podem aparecer como falta de reserva."
    )

_msg_ajuste = st.session_state.pop("bot_ajuste_reserva_msg", None)
if _msg_ajuste:
    (st.success if _msg_ajuste[0] else st.error)(str(_msg_ajuste[1]))

_btc_pbq_ui = sum(float(x.get("BTC") or 0) for x in (st.session_state.get("entradas_abertas") or []))
_livre_ui = float(st.session_state.get("binance_real_btc_livre") or 0)
_falta_ui = _btc_pbq_ui - _livre_ui
if st.session_state.get("bot_livro_carregado") and 1e-8 < _falta_ui <= AJUSTE_RESERVA_MAX_BTC + 1e-12:
    with st.expander("🛠️ Ajuste de reserva PBQ — confirmação manual", expanded=True):
        st.warning(
            f"Os lotes PBQ somam {_btc_pbq_ui:.8f} BTC, mas a Binance tem "
            f"{_livre_ui:.8f} BTC livres: faltam {_falta_ui:.8f} BTC. "
            "Se você já investigou a causa (por exemplo, diferença de taxa em BTC de "
            "vendas antigas), o ajuste reduz os lotes mais antigos por esse valor, "
            "mantém o custo pago, grava o ajuste no livro e libera a reserva."
        )
        _confirma = st.checkbox(
            "Confirmo que investiguei a diferença e quero ajustar a reserva PBQ.",
            key="ajuste_reserva_confirmar",
        )
        if st.button("Aplicar ajuste de reserva", key="ajuste_reserva_aplicar", disabled=not _confirma):
            st.session_state.bot_ajuste_reserva_msg = ajustar_reserva_pbq_confirmado()
            st.rerun()

if st.session_state.get("bot_movimentacoes_externas"):
    with st.expander("📒 Movimentações externas reconhecidas — Cartão Binance", expanded=False):
        st.caption(
            "Registros informados pelo usuário. Não são ordens PBQ e não entram "
            "no cálculo de lucro/prejuízo das negociações do robô."
        )
        linhas_mov = []
        for mov in st.session_state.bot_movimentacoes_externas:
            linhas_mov.append({
                "Data/hora": mov.get("data"),
                "Tipo": mov.get("tipo"),
                "BTC debitado": f"{float(mov.get('btc') or 0):.8f}",
                "USDT debitado": f"{float(mov.get('usdt') or 0):.8f}",
                "USDC debitado": f"{float(mov.get('usdc') or 0):.8f}",
                "BRL debitado": f"{float(mov.get('brl') or 0):.2f}",
                "ID Binance": mov.get("ordem"),
            })
        st.dataframe(pd.DataFrame(linhas_mov), use_container_width=True, hide_index=True)

permissoes_api = st.session_state.get("binance_api_permissoes")
if isinstance(permissoes_api, dict):
    leitura = permissoes_api.get("enableReading")
    trading = permissoes_api.get("enableSpotAndMarginTrading")
    saques = permissoes_api.get("enableWithdrawals")
    st.caption(
        f"Permissões Binance — Leitura: {'✅' if leitura else '❌'} | "
        f"Spot Trading: {'✅' if trading else '❌'} | "
        f"Saques: {'⚠️ habilitados' if saques else '✅ desabilitados'}"
    )

if st.session_state.get("binance_real") is True:
    if st.button("🔌 Desconectar Binance", use_container_width=True):
        st.session_state.binance_api_key = ""
        st.session_state.binance_api_secret = ""
        st.session_state.binance_real = None
        st.session_state.binance_real_erro = None
        st.session_state.binance_real_epoch = 0.0
        st.rerun()

def _sincronizar_widget(nome_estado, chave_widget):
    """Dá identidade fixa (key) ao campo da barra lateral.

    Sem key, o Streamlit recria o campo a cada mudança de valor, e cliques durante essa
    recriação podem cair no campo errado (ex.: ligar o robô sem querer). Com key, o campo
    mantém o valor do usuário e ainda acompanha mudanças feitas pelo próprio código."""
    atual = st.session_state.get(nome_estado)
    ultimo = st.session_state.get("_ultimo_" + chave_widget)
    if chave_widget not in st.session_state or (ultimo is not None and atual != ultimo):
        st.session_state[chave_widget] = atual


# ============================================================
# SIDEBAR
# ============================================================

st.sidebar.title("⚙️ Central de Controle")

_sincronizar_widget("robo_ligado", "w_robo_ligado")
st.session_state.robo_ligado = st.sidebar.toggle(
    "Robôs ligados — AUTORIZAR OPERAÇÕES REAIS",
    key="w_robo_ligado",
    help=(
        "Ligado: autoriza operações reais na Binance, sempre sob as regras da Mesa. "
        "Compras exigem sincronia de Técnico, Fluxo e Macro + Risco aprovado. "
        "Vendas podem ser ordenadas diretamente pelo Gerente quando um lote individual "
        "atingir a meta líquida de 3%, após revalidar preço, lote e saldo. "
        "Desligado: nenhuma ordem real é enviada."
    ),
)
st.session_state._ultimo_w_robo_ligado = st.session_state.robo_ligado

if st.session_state.robo_ligado:
    st.sidebar.warning(
        "MODO REAL AUTORIZADO: compras e vendas podem movimentar saldo Spot da Binance. "
        "Confira saldo, capital por entrada, posição máxima e permissões da API."
    )
else:
    st.sidebar.info("Modo real disponível, mas aguardando você ligar ‘Robôs ligados’. Nenhuma ordem é enviada enquanto estiver desligado.")

st.session_state.perfil = st.sidebar.selectbox(
    "Perfil de risco",
    [
        "Conservador",
        "Moderado",
        "Agressivo",
    ],
    index=[
        "Conservador",
        "Moderado",
        "Agressivo",
    ].index(st.session_state.perfil),
)

_sincronizar_widget("operacao_usdt", "w_operacao_usdt")
st.session_state.operacao_usdt = st.sidebar.number_input(
    "Capital por entrada (USDT)",
    min_value=float(MIN_OPERACAO_USDT),
    max_value=1000.0,
    step=1.0,
    key="w_operacao_usdt",
)
st.session_state._ultimo_w_operacao_usdt = st.session_state.operacao_usdt

_prot_antes = float(st.session_state.protecao_extrema_pct)
_max_antes = float(st.session_state.max_posicao_usdt)

_sincronizar_widget("max_posicao_usdt", "w_max_posicao_usdt")
st.session_state.max_posicao_usdt = st.sidebar.number_input(
    "Máximo da posição (USDT)",
    min_value=float(MIN_OPERACAO_USDT),
    max_value=5000.0,
    step=5.0,
    key="w_max_posicao_usdt",
)
st.session_state._ultimo_w_max_posicao_usdt = st.session_state.max_posicao_usdt

_sincronizar_widget("protecao_extrema_pct", "w_protecao_extrema_pct")
st.session_state.protecao_extrema_pct = st.sidebar.number_input(
    "Proteção extrema (%): pausar novas compras se a posição cair",
    min_value=1.0,
    max_value=100.0,
    step=1.0,
    key="w_protecao_extrema_pct",
    help=(
        "Padrão 6%. Se a posição ficar esse percentual abaixo do preço médio, o robô registra "
        "um alerta e NÃO faz novas compras (ele nunca vende no prejuízo). Use 100 para desativar: "
        "o robô continua comprando em queda, limitado pelo USDT disponível e pelo máximo da posição."
    ),
)
st.session_state._ultimo_w_protecao_extrema_pct = st.session_state.protecao_extrema_pct
if float(st.session_state.protecao_extrema_pct) >= 100.0:
    st.sidebar.warning(
        "Proteção extrema DESATIVADA: o robô pode continuar comprando durante uma queda longa, "
        "até acabar o USDT ou atingir o máximo da posição."
    )

if (
    float(st.session_state.protecao_extrema_pct) != _prot_antes
    or float(st.session_state.max_posicao_usdt) != _max_antes
):
    salvar_config_local(st.session_state.protecao_extrema_pct, st.session_state.max_posicao_usdt)

st.sidebar.markdown("---")
st.sidebar.subheader("🧠 IA Central")
st.session_state.ia_ativa = True
st.sidebar.caption("Qwen integrado e disponível automaticamente. Ele só trabalha quando você envia uma pergunta ou solicita uma análise/reunião.")
st.session_state.ia_modelo = st.sidebar.text_input(
    "Modelo local Ollama",
    value=st.session_state.ia_modelo,
    help="Modelo instalado no computador pelo Ollama. Padrão: qwen2.5:3b. Não usa chave paga de API.",
)
st.sidebar.caption("Modo local: requer o Ollama aberto e o modelo baixado. A execução real Spot está habilitada; ordens dependem da autorização explícita e das validações da estratégia.")
if st.sidebar.button("🧪 Solicitar análise da IA agora", use_container_width=True):
    st.session_state.ia_forcar_analise = True
    st.rerun()
st.sidebar.caption(f"IA: {st.session_state.ia_status}")

st.sidebar.markdown("---")
st.sidebar.subheader("📲 Telegram")
st.sidebar.caption(
    "Receba uma mensagem somente quando uma compra ou venda REAL do robô for executada."
)

st.session_state.telegram_notificacoes = st.sidebar.toggle(
    "Ativar notificações de compra/venda",
    value=st.session_state.telegram_notificacoes,
)

st.session_state.telegram_bot_token = st.sidebar.text_input(
    "Token do Bot Telegram",
    type="password",
    value=st.session_state.telegram_bot_token,
    placeholder="123456789:AA...",
    help="Token fornecido pelo @BotFather. Não compartilhe este token no chat.",
)

st.session_state.telegram_chat_id = st.sidebar.text_input(
    "Chat ID destinatário",
    value=st.session_state.telegram_chat_id,
    placeholder="Ex.: 123456789",
)

if st.sidebar.button("📨 Testar Telegram", use_container_width=True):
    ok_telegram, detalhe_telegram = testar_telegram()
    if ok_telegram:
        st.sidebar.success(detalhe_telegram)
    else:
        st.sidebar.error(detalhe_telegram)

if st.session_state.get("telegram_ultima_mensagem"):
    st.sidebar.caption(
        f"Telegram: {st.session_state.telegram_ultima_mensagem}"
    )

st.sidebar.markdown("---")

if st.sidebar.button(
    "🔄 Resetar sessão do robô",
    use_container_width=True,
):

    chaves_reset = [

        "sim_usdt",
        "sim_btc",
        "bot_btc",
        "bot_custo_usdt",
        "bot_preco_medio",
        "bot_ultima_ordem_id",
        "bot_ordens",
        "posicao_aberta",
        "preco_entrada",
        "preco_medio",
        "capital_total_posicao",
        "entradas_posicao",
        "taxas_binance_compra",
        "taxas_plataforma_compra",
        "entradas_abertas",
        "historico_operacoes",
        "historico_decisoes",
        "ciclos",
        "oportunidades",
        "oportunidades_compra",
        "oportunidades_venda",
        "operacoes_executadas",
        "operacoes_bloqueadas",
        "lucro_total",
        "prejuizo_total",
        "receita_plataforma",
        "taxas_binance_total",
        "cooldown_ate",
        "ultimo_snapshot",
        "ultimo_snapshot_hora",
        "snapshot_entrada",
        "chat_historico",
    ]

    for chave in chaves_reset:

        if chave in [
            "sim_usdt",
        ]:
            st.session_state[chave] = 0.0

        elif chave in [
            "sim_btc",
            "bot_btc",
            "bot_custo_usdt",
            "bot_preco_medio",
            "preco_entrada",
            "preco_medio",
            "capital_total_posicao",
            "taxas_binance_compra",
            "taxas_plataforma_compra",
            "lucro_total",
            "prejuizo_total",
            "receita_plataforma",
            "taxas_binance_total",
            "cooldown_ate",
        ]:
            st.session_state[chave] = 0.0

        elif chave in [
            "posicao_aberta",
        ]:
            st.session_state[chave] = False

        elif chave in [
            "entradas_posicao",
            "ciclos",
            "oportunidades",
            "oportunidades_compra",
            "oportunidades_venda",
            "operacoes_executadas",
            "operacoes_bloqueadas",
        ]:
            st.session_state[chave] = 0

        elif chave in [
            "entradas_abertas",
            "historico_operacoes",
            "historico_decisoes",
            "chat_historico",
        ]:
            st.session_state[chave] = []

        else:
            st.session_state[chave] = None

    st.rerun()


# ============================================================
# TÍTULO
# ============================================================

st.title("₿ Plataforma Bitcoin Quântica")

st.caption(
    "Monitoramento Binance Real + IA Central em modo consultivo + execução protegida pela validação da carteira"
)

# ============================================================
# ATUALIZAÇÃO DINÂMICA SEM RECARREGAR A PÁGINA INTEIRA
# ============================================================

def _painel_dinamico_corpo():
    if st.session_state.binance_api_key and st.session_state.binance_api_secret:
        agora_binance = time.time()
        if (
            st.session_state.binance_real is not True
            or agora_binance - st.session_state.binance_real_epoch >= REFRESH_SEGUNDOS
        ):
            st.session_state.binance_real_epoch = agora_binance
            ler_binance_real(
                st.session_state.binance_api_key,
                st.session_state.binance_api_secret,
                preservar_conexao=True,
            )

    # Primeiro reconcilia as operações reais do robô. Só depois o Gerente
    # fica autorizado a mandar uma nova ordem.
    if st.session_state.binance_real is True:
        recuperar_posicao_real()

    executar_ciclo_automatico(binance_publica)

    # A IA só consulta a API após solicitação explícita do usuário; nunca em cada ciclo do mercado.
    iniciar_analise_ia_em_segundo_plano()

    # ============================================================
    # PREÇO ATUAL
    # ============================================================

    preco_atual = 0.0

    # O preço BTC/USDT é público e já funcionava corretamente.
    # Mantemos essa leitura em tempo real independente da conexão da carteira privada.
    try:
        ticker_atual = obter_ticker(binance_publica)
        preco_atual = float(
            ticker_atual.get("last")
            or ticker_atual.get("close")
            or 0
        )
    except Exception:
        preco_atual = 0.0


    # ============================================================
    # MÉTRICAS PRINCIPAIS
    # ============================================================

    col1, col2, col3, col4, col5 = st.columns(5)

    col1.metric("BTC/USDT", formatar_usdt(preco_atual) if preco_atual > 0 else "—")

    col2.metric(
        "USDT disponível",
        formatar_usdt(st.session_state.binance_real_usdt_livre) if st.session_state.binance_real is True else "—",
    )

    col3.metric(
        "BTC disponível",
        f"{st.session_state.binance_real_btc_livre:.8f}" if st.session_state.binance_real is True else "—",
    )

    col4.metric(
        "Patrimônio real",
        formatar_usdt(st.session_state.binance_real_patrimonio) if st.session_state.binance_real is True else "—",
    )

    col5.metric(
        "Lucro realizado",
        formatar_usdt(st.session_state.lucro_total),
    )

    # ============================================================
    # CENTRAL DOS ROBÔS / GERENTE
    # ============================================================

    snapshot = st.session_state.get("ultimo_snapshot") or {}
    analises = snapshot.get("analises", {})
    consenso = snapshot.get("consenso", "AGUARDAR")

    with st.expander("🤖 Central dos Robôs", expanded=False):
        st.markdown("---")
        st.subheader("🤖 Central dos Robôs")

        m1, m2, m3, m4, m5, m6 = st.columns(6)
        m1.metric("Gerente", consenso)
        m2.metric("Medo & Ganância", f"{st.session_state.medo_ganancia_valor}/100" if st.session_state.medo_ganancia_valor is not None else "—")
        m3.metric("Ciclos analisados", st.session_state.ciclos)
        m4.metric("Oportunidades COMPRA", st.session_state.oportunidades_compra)
        m5.metric("Oportunidades VENDA", st.session_state.oportunidades_venda)
        m6.metric("Operações reais", st.session_state.operacoes_executadas)

        _motivo_compra = motivo_nao_comprar(consenso, preco_atual)
        st.caption(
            "ℹ️ Nova compra agora: "
            + (_motivo_compra if _motivo_compra else "nenhum bloqueio; a compra sai assim que o consenso for COMPRA.")
        )

        if analises:
            tabela_robos = []
            for nome in ["Técnico", "Fluxo", "Macro", "Risco", "Fibonacci"]:
                a = analises.get(nome, {})
                tabela_robos.append({
                    "Robô": nome,
                    "Sinal": a.get("sinal", "AGUARDAR"),
                    "Motivo": a.get("motivo", "Sem análise"),
                })
            tabela_robos.append({
                "Robô": "Gerente",
                "Sinal": consenso,
                "Motivo": "Consenso atual do conjunto de robôs + filtros",
            })
            st.dataframe(pd.DataFrame(tabela_robos), use_container_width=True, hide_index=True)
        else:
            st.info("Aguardando o primeiro ciclo dos robôs...")

    # ============================================================
    # IA CENTRAL
    # ============================================================

    with st.expander("🧠 IA Central — conversa e análise", expanded=False):
        renderizar_painel_ia()

    # ============================================================
    # FIBONACCI
    # ============================================================

    with st.expander("📐 Fibonacci — confirmação de mercado e tendência Swing", expanded=False):
        st.subheader("📐 Fibonacci — confirmação de mercado")

        fibonacci_ui = snapshot.get("fibonacci", analises.get("Fibonacci", {}))
        if fibonacci_ui:
            f1, f2, f3, f4 = st.columns(4)
            f1.metric("Zona", fibonacci_ui.get("zona", "—"))
            f2.metric("Nível próximo", fibonacci_ui.get("nivel_proximo") or "—")
            preco_fib_ui = fibonacci_ui.get("preco_nivel")
            f3.metric("Preço do nível", formatar_usdt(preco_fib_ui) if preco_fib_ui else "—")
            distancia_fib_ui = fibonacci_ui.get("distancia_pct")
            f4.metric("Distância", f"{distancia_fib_ui * 100:.3f}%" if distancia_fib_ui is not None else "—")

            tendencia_swing_ui = fibonacci_ui.get("tendencia", "Indefinida")
            topo_swing_ui = (
                formatar_usdt(fibonacci_ui.get("swing_high"))
                if fibonacci_ui.get("swing_high")
                else "—"
            )
            fundo_swing_ui = (
                formatar_usdt(fibonacci_ui.get("swing_low"))
                if fibonacci_ui.get("swing_low")
                else "—"
            )

            st.markdown(
                f"""<div style=\"display:flex; align-items:center; width:100%; font-size:0.9rem;\">
                    <div style=\"width:28%;\">Tendência do swing: {tendencia_swing_ui}</div>
                    <div style=\"width:36%; text-align:center;\">Topo: <span style=\"color:#22c55e; font-weight:600;\">{topo_swing_ui}</span></div>
                    <div style=\"width:36%; text-align:center;\">Fundo: <span style=\"color:#22c55e; font-weight:600;\">{fundo_swing_ui}</span></div>
                </div>""",
                unsafe_allow_html=True,
            )

            niveis_fib = fibonacci_ui.get("niveis", {})
            if niveis_fib:
                st.dataframe(
                    pd.DataFrame([
                        {"Nível": nivel, "Preço": valor}
                        for nivel, valor in niveis_fib.items()
                    ]),
                    use_container_width=True,
                    hide_index=True,
                )

            st.info(
                "Fibonacci não cria ordem sozinho. Ele apenas confirma uma decisão dos outros robôs "
                "ou bloqueia uma compra/venda quando o preço está em uma zona de resistência/suporte contrária."
            )

    # ============================================================
    # POSIÇÃO / ENTRADAS
    # ============================================================

    with st.expander("📌 Posição atual", expanded=False):
        st.subheader("📌 Posição atual")

        if st.session_state.posicao_aberta:
            variacao = (preco_atual / st.session_state.preco_medio - 1) if st.session_state.preco_medio else 0.0
            valor_posicao = st.session_state.bot_btc * preco_atual
            resultado_estimado = valor_posicao - st.session_state.capital_total_posicao - st.session_state.taxas_binance_compra - st.session_state.taxas_plataforma_compra

            p1, p2, p3, p4, p5 = st.columns(5)
            p1.metric(
                "Entradas",
                sum(1 for x in (st.session_state.entradas_abertas or [])
                    if float(x.get("BTC") or 0) >= BINANCE_MIN_BTC_VENDA - 1e-12),
            )
            p2.metric("Preço médio", formatar_usdt(st.session_state.preco_medio))
            p3.metric("BTC", f"{st.session_state.bot_btc:.8f}")
            p4.metric("Variação", f"{variacao * 100:+.3f}%")
            lucro_liquido_ui, lucro_liquido_pct_ui = calcular_resultado_liquido_posicao(preco_atual)
            p5.metric("Resultado líquido", f"{formatar_usdt(lucro_liquido_ui)} ({lucro_liquido_pct_ui * 100:+.2f}%)")

            st.caption(
                f"🎯 Alvo de realização: +{MIN_LUCRO_LIQUIDO_VENDA_PCT * 100:.1f}% líquido | "
                f"Preço médio consolidado: {formatar_usdt(st.session_state.preco_medio)} | "
                f"Entradas acumuladas: {st.session_state.entradas_posicao}"
            )

            if st.session_state.entradas_abertas:
                _vendaveis = [x for x in st.session_state.entradas_abertas
                              if float(x.get("BTC") or 0) >= BINANCE_MIN_BTC_VENDA - 1e-12]
                _poeira = [x for x in st.session_state.entradas_abertas
                           if 0 < float(x.get("BTC") or 0) < BINANCE_MIN_BTC_VENDA - 1e-12]
                if _poeira:
                    _btc_poeira = sum(float(x.get("BTC") or 0) for x in _poeira)
                    st.caption(
                        f"🧹 Poeira acumulada: {len(_poeira)} resíduo(s) = {_btc_poeira:.8f} BTC "
                        f"(≈ {formatar_usdt(_btc_poeira * preco_atual)}). Fica reservada e o Gerente a ignora; "
                        f"não pode ser vendida sozinha (mínimo da Binance: {BINANCE_MIN_BTC_VENDA:.5f} BTC)."
                    )
                    _conf_poeira = st.checkbox(
                        "Vou converter/enviar essa poeira para fora e quero tirá-la do livro "
                        "(o Host deixa de reservá-la).",
                        key="retirar_poeira_confirmar",
                    )
                    if st.button("Retirar poeira do livro", key="retirar_poeira_aplicar", disabled=not _conf_poeira):
                        st.session_state.bot_ajuste_reserva_msg = retirar_poeira_do_livro_confirmado()
                        st.rerun()
                if _vendaveis:
                    _df_lotes = pd.DataFrame(_vendaveis)
                    _df_lotes = _df_lotes[[c for c in _df_lotes.columns if not str(c).startswith("_")]]
                    st.dataframe(
                        _df_lotes, use_container_width=True, hide_index=True,
                        **({"height": 390} if len(_df_lotes) > 10 else {}),
                    )
        else:
            st.info("Nenhuma posição aberta no momento.")

    # ============================================================
    # CHAT DOS ROBÔS
    # ============================================================

    with st.expander("💬 Chat dos Robôs", expanded=False):
        st.subheader("💬 Sala de conversa dos robôs")
        destinatario = st.selectbox(
            "Falar com",
            ["Todos", "IA Central", "Técnico", "Fluxo", "Macro", "Risco", "Fibonacci", "Gerente", "Executor"],
            key="chat_destinatario_ui",
        )

        st.caption("Em ‘Todos’, os especialistas fazem uma reunião e o Gerente apresenta a conclusão. A IA é consultiva; não envia ordens. O quadro mostra as 10 mensagens mais recentes.")
        with st.container(height=380, border=True):
            mensagens_visiveis = st.session_state.chat_historico[-10:]
            if not mensagens_visiveis:
                st.caption("Nenhuma mensagem ainda. Escolha com quem falar e envie sua pergunta no campo de conversa abaixo.")
            for msg in mensagens_visiveis:
                autor = msg.get("autor", "Sistema")
                texto = msg.get("mensagem", "")
                hora = msg.get("hora", "")
                st.caption(f"{hora} — {autor}")
                st.write(texto)

        if st.session_state.get("ia_pergunta_pendente"):
            st.info("Existe uma pergunta da IA que falhou anteriormente. Ela não será reenviada sem sua autorização.")
            if st.button("↻ Tentar pergunta pendente novamente", key="ia_reenviar_pergunta_pendente"):
                pergunta_pendente = st.session_state.ia_pergunta_pendente
                resposta_pendente = responder_chat(pergunta_pendente, "IA Central")
                st.session_state.chat_historico.append({
                    "hora": agora_str(), "autor": "Você (reenvio)", "mensagem": pergunta_pendente,
                })
                st.session_state.chat_historico.append({
                    "hora": agora_str(), "autor": "IA Central", "mensagem": resposta_pendente,
                })
                if not str(resposta_pendente).startswith("Não consegui consultar a IA agora"):
                    st.session_state.ia_pergunta_pendente = None
                st.rerun()

        pergunta = st.chat_input("Pergunte aos robôs: como estamos? há divergências? qual o risco?")
        if pergunta:
            resposta = responder_chat(pergunta, destinatario)
            st.session_state.chat_historico.append({
                "hora": agora_str(),
                "autor": "Você",
                "mensagem": pergunta,
            })
            st.session_state.chat_historico.append({
                "hora": agora_str(),
                "autor": "Reunião dos robôs" if destinatario == "Todos" else destinatario,
                "mensagem": resposta,
            })
            if destinatario == "IA Central" and not str(resposta).startswith("Não consegui consultar a IA agora"):
                st.session_state.ia_pergunta_pendente = None
            st.rerun()

    # ============================================================
    # HISTÓRICO
    # ============================================================

    with st.expander("📜 Histórico de operações", expanded=False):
        st.subheader("📜 Histórico de operações")
        if st.session_state.historico_operacoes:
            st.dataframe(
                pd.DataFrame(st.session_state.historico_operacoes).tail(50).iloc[::-1].reset_index(drop=True),
                use_container_width=True,
                hide_index=True,
                **({"height": 390} if len(st.session_state.historico_operacoes) > 10 else {}),
            )
        else:
            st.info("Nenhuma operação concluída ainda. As entradas abertas aparecem na seção Posição atual.")

    with st.expander("🧠 Histórico de ciclo", expanded=False):
        if st.session_state.historico_decisoes:
            st.dataframe(
                pd.DataFrame(st.session_state.historico_decisoes).tail(50).iloc[::-1].reset_index(drop=True),
                use_container_width=True,
                hide_index=True,
                **({"height": 390} if len(st.session_state.historico_decisoes) > 10 else {}),
            )
        else:
            st.info("Aguardando decisões dos robôs...")

    st.subheader("💰 Resultado das operações reais")
    a1, a2 = st.columns(2)
    a1.metric("Lucro", formatar_usdt(st.session_state.lucro_total))
    a2.metric("Taxas Binance", formatar_usdt(st.session_state.taxas_binance_total))

    st.subheader("🛡️ Regras de segurança")
    st.markdown(
        "- Robôs analisam continuamente o BTC/USDT.\n"
        "- O Gerente exige consenso antes da compra.\n"
        "- Risco precisa aprovar a entrada.\n"
        "- Uma venda automática só é autorizada se a posição consolidada tiver lucro líquido suficiente para cobrir as taxas e atingir o alvo.\n"
        "- Queda comum não autoriza venda com prejuízo; ao atingir -6%, a proteção extrema registra alerta, mas não liquida automaticamente.\n"
        "- A venda automática por lote exige meta líquida mínima de +3%, confirmada novamente na Binance antes da ordem.\n"
        "- As ordens são enviadas somente com a Binance realmente conectada e o botão de autorização ligado.\n"
        "- O robô só vende BTC que ele próprio comprou nesta sessão.\n"
        "- Retiradas não são aceitas pela aplicação."
    )


    # ============================================================
    # PAINEL BINANCE REAL
    # ============================================================

    st.markdown("---")

    st.subheader("🔐 BINANCE REAL — TRADING SPOT")

    st.info(
        "Este painel consulta a carteira Spot da Binance e, quando a API possui permissão Spot Trading, permite compras e vendas reais. Retiradas não são aceitas pela aplicação."
    )

    if st.session_state.binance_real is True:

        st.success(
            f"🟢 API Binance conectada — "
            f"última leitura: "
            f"{st.session_state.binance_real_ultima_atualizacao}"
        )

        r1, r2, r3, r4 = st.columns(4)

        r1.metric(
            "USDT real",
            formatar_usdt(
                st.session_state.binance_real_usdt
            ),
        )

        r2.metric(
            "BTC real",
            f"{st.session_state.binance_real_btc:.8f}",
        )

        r3.metric(
            "Valor do BTC",
            formatar_usdt(
                st.session_state.binance_real_valor_btc
            ),
        )

        r4.metric(
            "Patrimônio USDT + BTC",
            formatar_usdt(
                st.session_state.binance_real_patrimonio
            ),
        )

        st.caption(
            "O patrimônio acima considera apenas USDT + BTC. "
            "Outros ativos da carteira aparecem na tabela abaixo."
        )

        # --------------------------------------------------------
        # LIVRE / EM USO
        # --------------------------------------------------------

        l1, l2 = st.columns(2)

        l1.metric(
            "USDT disponível",
            formatar_usdt(
                st.session_state.binance_real_usdt_livre
            ),
        )

        l2.metric(
            "BTC disponível",
            f"{st.session_state.binance_real_btc_livre:.8f}",
        )

        # --------------------------------------------------------
        # ATIVOS
        # --------------------------------------------------------

        if st.session_state.binance_real_ativos:

            with st.expander("💼 Ativos encontrados na Binance", expanded=False):
                st.markdown("### Ativos encontrados na Binance")

                df_ativos = pd.DataFrame(
                    st.session_state.binance_real_ativos
                )

                st.dataframe(
                    df_ativos,
                    use_container_width=True,
                    hide_index=True,
                )

    else:

        st.warning(
            "🔴 Binance REAL — OFF LINE"
        )

        if st.session_state.binance_real_erro:

            st.code(
                st.session_state.binance_real_erro
            )

        st.markdown(
            """
    **Como conectar:** use os campos acima e clique em **🔐 Conectar Binance**.

    **Segurança:** habilite **Spot Trading** para permitir as ordens deste robô.
    Mantenha **Withdrawals/retiradas desabilitadas**. Não habilite Margin ou Futures.
    A chave digitada não é colocada no código nem exibida na tela.
            """
        )

        st.caption(
            "A carteira consultada é a carteira Spot da Binance. As operações automáticas, quando liberadas pelo consenso, são reais."
        )




if hasattr(st, "fragment"):
    _painel_dinamico = st.fragment(run_every=f"{REFRESH_SEGUNDOS}s")(_painel_dinamico_corpo)
    _painel_dinamico()
else:
    if st_autorefresh is not None:
        st_autorefresh(interval=REFRESH_SEGUNDOS * 1000, key="refresh_global_fallback")
    _painel_dinamico_corpo()

# ============================================================
# APOIO AO PROJETO OPEN SOURCE
# ============================================================
st.markdown("---")
st.markdown("### ❤️ Apoie o projeto")
st.caption("Este projeto é open source e gratuito. Se quiser contribuir voluntariamente para ajudar no desenvolvimento, você pode enviar BTC para:")
st.code("bc1qg29heq9n8nmvve4mn59strtsjte7zrgl5chakq", language="text")
st.caption("Doação voluntária — não é cobrado para usar a plataforma.")

# ============================================================
# VERSÃO
# ============================================================
st.markdown("---")
st.caption(
    "Host 3 — IA Local Qwen | Execução real Spot habilitada | Recuperação PBQ | Oportunidades COMPRA/VENDA"
)
