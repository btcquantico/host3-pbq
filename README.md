# Host 3 — Plataforma Bitcoin Quântica (PBQ)
> ## 🚀 Começo rápido (Windows)
> 1. Instale o **Python** em https://www.python.org/downloads/ (marque **Add python.exe to PATH**).
> 2. **Só na primeira vez:** dê dois cliques em **`INSTALAR_DEPENDENCIAS.bat`** e espere terminar.
> 3. Dê dois cliques em **`ABRIR_HOST3.vbs`**. Sem o passo 2, o Host não abre.
> 4. A mensagem "IA: consulta indisponível" é normal sem o Ollama. O robô funciona sem ele.

Robô de acompanhamento e negociação de **BTC/USDT no mercado Spot da Binance**, com painel em Streamlit,
inicialização por dois cliques no Windows e IA local opcional (Ollama). Projeto **open source, gratuito e em fase BETA**.

> ## ⚠️ Leia antes de usar
> - Este software pode enviar **ordens reais** com o seu dinheiro. Ele é **beta**: pode ter erros.
> - **Não é recomendação de investimento** e não promete lucro. Você pode perder tudo o que colocar.
> - A estratégia é de **acumulação**: lotes ficam abertos até atingir a meta (+3% líquido por lote) e **podem ficar em prejuízo por tempo indeterminado**.
> - Comece com **valores pequenos**. O risco é todo seu (veja a licença: sem garantia).
> - Suas chaves ficam **somente no seu computador**. Nunca publique chaves, prints com chaves ou seus arquivos `livro_contabil_pbq.json` e `movimentos_externos_locais.json`.

## Como funciona (resumo)
- **Lotes PBQ**: cada compra do robô é um lote independente, identificado na Binance pelo `clientOrderId` que começa com `PBQ_`. Cada lote tem a própria meta de **+3% líquido** depois das taxas.
- **O robô só mexe no BTC que ele mesmo comprou.** BTC que você comprou à mão, recebeu ou deixou na carteira é tratado como "externo" e não é vendido pelo robô.
- **Reconciliação**: ao abrir, o Host confere os lotes com o saldo livre da Binance. Se o BTC livre for **menor** que a soma dos lotes, ele **bloqueia as operações** (`RESERVA PBQ NÃO COBERTA`) para proteger o seu patrimônio.
- Limites padrão: **11 USDT por entrada** e **60 USDT de posição máxima** (alteráveis no painel).
- Apenas **Spot**: sem margem, sem futuros, **sem funções de saque ou transferência**.
- A IA local (Ollama + `qwen2.5:3b`) é **consultiva**: conversa e análises, nunca envia ordens.

## Requisitos
| O quê | Como |
|---|---|
| Windows (o inicializador de dois cliques é para Windows) | — |
| **Python 3.10 ou mais novo** (testado pelo autor com 3.13) | https://www.python.org/downloads/ (marque **Add python.exe to PATH**) |
| Bibliotecas (`streamlit`, `ccxt`, `pandas`) | rode `INSTALAR_DEPENDENCIAS.bat` uma vez |
| Conta na Binance + chave de API | veja abaixo |
| *(opcional)* **Ollama** + modelo de IA | https://ollama.com/download e depois `ollama pull qwen2.5:3b` (o modelo tem alguns GB e **não** vai neste repositório) |

> O **Visual Studio não é necessário** para usar o Host. Ele só serve para quem quer editar o código.

## Instalação
1. Baixe o ZIP deste repositório (botão **Code → Download ZIP**) e extraia numa pasta nova.
2. Dê dois cliques em **`INSTALAR_DEPENDENCIAS.bat`** (só na primeira vez).
3. Dê dois cliques em **`ABRIR_HOST3.vbs`**. O navegador abre em `http://localhost:8503`.
   - Alternativa manual: `python -m streamlit run Host3_IA_Central_Reuniao.py --server.port 8503`
4. Erros de inicialização ficam em `Host3_execucao.log` e `Host3_erros.log`, na própria pasta.
5. **Desligue a tradução automática do navegador** nessa aba: ela costuma bagunçar os painéis do Streamlit.

## Chave de API da Binance (obrigatório ler)
Crie a chave em *Gerenciamento de API* na Binance com:
- ✅ **Ativar leitura** e ✅ **Ativar Spot Trading**
- ❌ **Saques DESABILITADOS** (o Host não precisa e não tem função de saque)
- 🔒 **Restrinja por IP** ao IP do seu computador, se puder

Cole a Key e o Secret nos campos de conexão da Binance, na tela principal do Host. Eles ficam só na memória da sessão e **não são gravados em disco**.
Nada começa sozinho: é preciso conectar a API e **ligar explicitamente** "Robôs ligados — AUTORIZAR OPERAÇÕES REAIS".

## Pagamentos do cartão e outros movimentos fora do robô
Cada pessoa usa a exchange de um jeito: cartão Binance que debita BTC, compra manual na queda, conversão de poeira, resgate do Earn…
Esses movimentos **não aparecem nos trades** e fazem a carteira parecer menor que os lotes. Registre-os em
`movimentos_externos_locais.json` (copie `movimentos_externos_locais.exemplo.json`). Esse arquivo é **só seu**, está no `.gitignore`.
Dica: configure o cartão para pagar primeiro com BRL/USDT, e não com o BTC reservado do robô.

## Se algo der errado
O Host prefere **bloquear** a operar com dados que não fecham. Se aparecer `RESERVA PBQ NÃO COBERTA`:
1. **Não** insista em reabrir nem mexa na carteira por fora até entender a diferença.
2. Rode `ferramentas/diagnostico_btc.py` (somente leitura, use uma chave só de leitura). Ele lista trades, taxas, depósitos, saques e concilia o saldo.
3. Se a falta for pequena (até 0,00001 BTC) e você entendeu a causa, o painel oferece um **ajuste de reserva manual**, com confirmação, que fica registrado no livro.
4. Abra uma *issue* com o relatório (veja `CONTRIBUTING.md`), **sem chaves**.

## Estado do projeto e roadmap
- **Hoje:** Binance Spot, par BTC/USDT.
- Link para abrir conta na binance: https://www.binance.com/register?ref=212363897 
- **Ideias futuras** (contribuições bem-vindas): modo de simulação sem dinheiro real; acumulador de poeira (resíduos abaixo do mínimo); suporte a outras corretoras via `ccxt` — cada corretora tem taxas, quantidades mínimas, nomes de parâmetros e históricos diferentes, então exige um adaptador e testes reais por corretora; instalador com Python embutido.

## Testes
```
python tests/test_reserva_e_taxas.py
```

## Contribuir
Leia o [`CONTRIBUTING.md`](CONTRIBUTING.md). Relatos de uso real (como você opera na sua conta) ajudam muito a achar casos que o robô ainda não conhece.

## Doação (opcional)
O uso é gratuito. Se quiser ajudar no desenvolvimento, doação voluntária 
Bitcoin:

bc1qg29heq9n8nmvve4mn59strtsjte7zrgl5chakq

USDT: BSC BNB Smart Chain (BEP20)

0x2136e390bd6db0fda345aa9a7764795c72f12296

USDT: TRON Tron

TPSsPvudggKmKMaqKLUfb1ponDD54488Tw 

confira a rede a ser enviada rede diferente os fundos serao perdidos ou retornados a carteira de origem 


## Licença
[MIT](LICENSE) — uso livre, **sem garantia de qualquer tipo**.


                                                                                     Eclesiastes 11:1-2
