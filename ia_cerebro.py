"""IA Central local da Plataforma Bitcoin Quântica - Host 3.

Usa Ollama local. As reuniões são feitas em etapas independentes: especialistas
respondem primeiro e o Gerente-Geral conclui por último. Módulo consultivo;
sem integração com a Binance ou funções de envio de ordens.
"""
import json
import urllib.error
import urllib.request

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MODELO_PADRAO = "qwen2.5:3b"

INSTRUCOES_BASE = """Você é a IA Central consultiva de uma plataforma de análise BTC/USDT.
Responda sempre em português brasileiro, com prudência, sem prometer lucro e sem afirmar que prevê o mercado.
Use exclusivamente os dados fornecidos; indique explicitamente quando faltarem dados. Diferencie observação de hipótese.
Nunca invente preços, indicadores, volume, notícias, saldos, posições, horários ou resultados.
REGRA FUNDAMENTAL DE POSIÇÃO: este sistema opera BTC/USDT Spot, sem margem e sem futuros. Portanto, não existe posição vendida/short neste sistema. Se posicao_aberta=false ou status_posicao_robo indicar SEM POSIÇÃO ABERTA, diga exatamente que não há posição PBQ aberta. Saldo BTC igual a zero NÃO prova que houve venda; saldo USDT disponível NÃO representa posição vendida. Nunca deduza compra ou venda pelo saldo isolado. Só afirme que houve venda quando houver registro explícito de ordem de venda confirmada no histórico fornecido. Se os campos de posição divergirem, declare DIVERGÊNCIA DE DADOS e não escolha um valor por conta própria.
Você NÃO pode enviar ordens, autorizar o Executor, ignorar regras de risco ou tratar sua opinião como garantia.
A decisão operacional pertence às regras determinísticas do programa e às autorizações existentes.
Não invente notícias em tempo real: você não tem navegação web nesta conversa.
"""

ESPECIALISTAS = (
    ("TÉCNICO", "Técnico", "Analise somente preço, tendência e indicadores técnicos que estejam efetivamente presentes no snapshot. Não presuma candles, médias, RSI, suportes ou resistências ausentes."),
    ("FLUXO", "Fluxo", "Analise somente volume, fluxo e pressão compradora/vendedora que estejam efetivamente presentes no snapshot. Se não houver dados de fluxo/volume, declare isso e não deduza pressão pelo preço isolado."),
    ("MACRO", "Macro", "Analise somente informações macroeconômicas que estejam efetivamente presentes no snapshot. Não invente notícias, calendário, juros, eventos ou contexto externo."),
    ("RISCO", "Risco", "Faça uma avaliação conservadora: dados ausentes, divergências, posição/saldo se informados, exposição e motivos para bloquear ou aguardar. Não autorize ordens nem altere regras."),
    ("FIBONACCI", "Fibonacci", "Analise somente níveis, zona, tendência e distância de Fibonacci presentes no snapshot. Não invente níveis nem trate Fibonacci isoladamente como gatilho."),
)


def resumir_snapshot_ia(snapshot):
    """Retorna apenas campos necessários à análise, limitando o tamanho."""
    if not isinstance(snapshot, dict):
        return {}
    analises = snapshot.get("analises") or {}
    robos = {}
    for nome in ("Técnico", "Fluxo", "Macro", "Risco", "Fibonacci"):
        item = analises.get(nome) or {}
        robos[nome] = {
            "sinal": str(item.get("sinal", "AGUARDAR"))[:40],
            "motivo": str(item.get("motivo", "Sem informação"))[:240],
        }
    fib = snapshot.get("fibonacci") or analises.get("Fibonacci") or {}
    return {
        "ativo": "BTC/USDT",
        "ciclo": snapshot.get("ciclo"),
        "hora_snapshot": snapshot.get("hora"),
        "preco_btc_usdt": snapshot.get("preco"),
        "consenso_gerente": snapshot.get("consenso", "AGUARDAR"),
        "medo_ganancia": snapshot.get("medo_ganancia_valor"),
        "classificacao_medo_ganancia": snapshot.get("medo_ganancia_classificacao"),
        "robos": robos,
        "fibonacci": {
            "zona": str(fib.get("zona", "Indefinida"))[:80],
            "tendencia": str(fib.get("tendencia", "Indefinida"))[:80],
            "nivel_proximo": str(fib.get("nivel_proximo", "—"))[:80],
            "preco_nivel": fib.get("preco_nivel"),
            "distancia_pct": fib.get("distancia_pct"),
            "motivo": str(fib.get("motivo", ""))[:240],
        },
        "posicao_aberta": bool(snapshot.get("posicao", False)),
        "status_posicao_robo": (
            "POSIÇÃO PBQ ABERTA — BTC registrado pelo robô"
            if bool(snapshot.get("posicao", False)) and float(snapshot.get("btc") or 0) > 0
            else "DIVERGÊNCIA DE DADOS — posição marcada aberta, mas BTC PBQ zerado"
            if bool(snapshot.get("posicao", False))
            else "SEM POSIÇÃO ABERTA — não inferir venda nem posição short"
        ),
        "btc_posicao_robo": snapshot.get("btc"),
        "usdt_livre": snapshot.get("saldo"),
        "mercado": "SPOT — sem margem, sem futuros e sem posição short",
    }


def _extrair_texto_ollama(payload):
    message = payload.get("message") or {}
    texto = message.get("content")
    if not texto:
        raise RuntimeError("O Ollama respondeu, mas não retornou texto.")
    return str(texto).strip()


def _chamar_ollama(modelo, mensagens, timeout=120, max_tokens=350, temperatura=0.2, formato=None):
    body_obj = {
        "model": modelo,
        "messages": mensagens,
        "stream": False,
        "options": {"num_predict": int(max_tokens), "temperature": float(temperatura), "num_ctx": 4096},
        "keep_alive": "10m",
    }
    if formato:
        body_obj["format"] = formato
    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(body_obj, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=int(timeout)) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detalhe = ""
        try:
            detalhe = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detalhe = str(exc)
        raise RuntimeError(f"Ollama local HTTP {exc.code}: {detalhe[:350]}") from None
    except urllib.error.URLError as exc:
        motivo = str(getattr(exc, "reason", exc))
        raise RuntimeError(
            "Não consegui conectar ao Ollama local. Confira se o Ollama está aberto e se o modelo "
            f"'{modelo}' está instalado. Endereço esperado: http://127.0.0.1:11434. Detalhe: {motivo[:180]}"
        ) from None
    return _extrair_texto_ollama(payload)


EXEMPLO_JSON_ANALISE = (
    '{"sinal":"AGUARDAR","confianca":55,"resumo":"frase curta","riscos":["risco 1"],"justificativa":"frase curta"}'
)


def _analise_valida(texto):
    """True se o texto é um JSON (objeto) com 'sinal' e 'resumo' ou 'justificativa'."""
    candidato = str(texto or "").strip()
    if candidato.startswith("```"):
        candidato = candidato.strip("`")
        if candidato.lower().startswith("json"):
            candidato = candidato[4:].strip()
    try:
        dados = json.loads(candidato)
    except Exception:
        return False
    return isinstance(dados, dict) and "sinal" in dados and ("resumo" in dados or "justificativa" in dados)


def consultar_ia(api_key, snapshot, pergunta=None, modelo=MODELO_PADRAO, timeout=300):
    """Consulta o modelo local. api_key é mantido por compatibilidade e ignorado."""
    modelo = str(modelo or MODELO_PADRAO).strip()
    contexto = json.dumps(resumir_snapshot_ia(snapshot), ensure_ascii=False, separators=(",", ":"), default=str)
    if pergunta:
        prompt = (
            "Contexto atual da plataforma (JSON):\n" + contexto +
            "\n\nPergunta do usuário: " + str(pergunta)[:1200] +
            "\nResponda de forma direta e clara. Explique limitações dos dados quando necessário. "
            "Não dê ordens de compra/venda como certezas e não execute ações."
        )
        max_tokens, formato = 650, None
    else:
        prompt = (
            "Avalie este snapshot atual. Retorne APENAS JSON válido com as chaves: sinal "
            "(OBSERVAR, AGUARDAR, COMPRA ou VENDA), confianca (0 a 100, confiança na leitura, "
            "não probabilidade garantida), resumo, riscos (lista) e justificativa. "
            "Não transforme o sinal em ordem. Se os dados forem insuficientes ou conflitantes, "
            "use OBSERVAR ou AGUARDAR. Formato obrigatório, exatamente estas chaves, por exemplo: "
            + EXEMPLO_JSON_ANALISE + "\nSnapshot:\n" + contexto
        )
        max_tokens, formato = 600, "json"
    texto = _chamar_ollama(
        modelo,
        [{"role": "system", "content": INSTRUCOES_BASE}, {"role": "user", "content": prompt}],
        timeout=timeout, max_tokens=max_tokens, temperatura=0.2, formato=formato,
    )
    if not pergunta:
        if _analise_valida(texto):
            return texto
        # Modelos pequenos às vezes devolvem um JSON com chaves erradas. Tenta mais uma vez,
        # lembrando o formato; se falhar de novo, avisa em vez de exibir "OBSERVADOR 0%".
        texto = _chamar_ollama(
            modelo,
            [
                {"role": "system", "content": INSTRUCOES_BASE},
                {"role": "user", "content": prompt + "\nSua resposta anterior não seguiu o formato. "
                 "Responda APENAS com um JSON neste formato: " + EXEMPLO_JSON_ANALISE},
            ],
            timeout=timeout, max_tokens=max_tokens, temperatura=0.2, formato=formato,
        )
        if not _analise_valida(texto):
            raise RuntimeError(
                "A IA local respondeu fora do formato esperado (faltaram as chaves 'sinal' e 'resumo'). "
                "Solicite nova análise ou use o chat da IA."
            )
    return texto


def consultar_reuniao(snapshot, pergunta, modelo=MODELO_PADRAO, timeout=120):
    """Executa pareceres independentes; falhas individuais não cancelam a reunião."""
    modelo = str(modelo or MODELO_PADRAO).strip()
    contexto_obj = resumir_snapshot_ia(snapshot)
    contexto = json.dumps(contexto_obj, ensure_ascii=False, separators=(",", ":"), default=str)
    assunto = str(pergunta or "Análise geral do cenário atual")[:1200]
    pareceres = []

    for titulo, chave, missao in ESPECIALISTAS:
        prompt = f"""REUNIÃO DA MESA — PARECER INDIVIDUAL: {titulo}
Assunto: {assunto}
Responsabilidade: {missao}
Snapshot (JSON):
{contexto}
Responda brevemente com SINAL DA ÁREA (COMPRA, VENDA, AGUARDAR ou SEM DADOS), EVIDÊNCIAS, LIMITAÇÕES e POSIÇÃO DA ÁREA. Cite somente dados presentes. Não conclua pela mesa inteira."""
        try:
            resposta = _chamar_ollama(
                modelo,
                [
                    {"role": "system", "content": INSTRUCOES_BASE + f" Você é exclusivamente o especialista {chave}."},
                    {"role": "user", "content": prompt},
                ],
                timeout=timeout, max_tokens=220, temperatura=0.15,
            )
            pareceres.append((titulo, resposta[:1100]))
        except Exception as exc:
            # Não interrompe os demais especialistas por uma única demora.
            pareceres.append((titulo, f"SEM DADOS — consulta individual falhou: {type(exc).__name__}: {str(exc)[:180]}"))

    bloco_pareceres = "\n\n".join(f"[{titulo}]\n{texto}" for titulo, texto in pareceres)
    prompt_gerente = f"""ETAPA FINAL — GERENTE-GERAL BTC/USDT. Você fala por último.
Assunto: {assunto}
Snapshot original (JSON):
{contexto}
PARECERES:
{bloco_pareceres}
Apresente: 1) CONSENSO (COMPRA, VENDA, OBSERVAR ou AGUARDAR); 2) alinhamento/divergências por área; 3) áreas sem dados; 4) oportunidade de compra/venda ou SEM OPORTUNIDADE CONFIRMADA; 5) evidências; 6) condições necessárias para reconsiderar.
Não esconda falhas ou conflitos. Dados insuficientes, conflito relevante ou Risco contrário exigem OBSERVAR/AGUARDAR. Não autorize Executor nem transforme análise em ordem. Nunca invente dados."""
    try:
        conclusao = _chamar_ollama(
            modelo,
            [
                {"role": "system", "content": INSTRUCOES_BASE + " Você é o Gerente-Geral e fala exclusivamente por último."},
                {"role": "user", "content": prompt_gerente},
            ],
            timeout=max(180, timeout), max_tokens=550, temperatura=0.15,
        )
    except Exception as exc:
        conclusao = ("👔 GERENTE-GERAL — CONCLUSÃO FINAL\n" 
                     "AGUARDAR. Não foi possível concluir a síntese final do Qwen. "
                     f"Falha: {type(exc).__name__}: {str(exc)[:220]}. Nenhuma ordem é autorizada.")

    emojis = {"TÉCNICO": "🛠️", "FLUXO": "📊", "MACRO": "🌐", "RISCO": "🛡️", "FIBONACCI": "📐"}
    secoes = [f"{emojis.get(titulo, '')} {titulo}\n{texto}" for titulo, texto in pareceres]
    secoes.append(conclusao)
    return "\n\n".join(secoes)[:9000]
