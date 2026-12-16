# Host 3 — Plataforma Bitcoin Quântica (PBQ)

Robô de acompanhamento e negociação de **BTC/USDT no mercado Spot da Binance**, com painel em Streamlit,
inicialização por dois cliques no Windows e IA local opcional (Ollama). Projeto **open source, gratuito e em fase BETA**.

> ## 🚀 Começo rápido (Windows)
> 1. Instale o **Python** em https://www.python.org/downloads/ (marque **Add python.exe to PATH**).
> 2. **Só na primeira vez:** dê dois cliques em **`INSTALAR_DEPENDENCIAS.bat`** e espere terminar.
> 3. Dê dois cliques em **`ABRIR_HOST3.vbs`**. Sem o passo 2, o Host não abre.
> 4. "IA: consulta indisponível" é normal sem o Ollama; o robô funciona sem ele.
> 5. Desligue a **tradução automática** do navegador nessa aba.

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
- **Regra de acumulação:** cada lote só é vendido com lucro líquido de pelo menos +3%. O robô **nunca realiza prejuízo**, mas isso também significa que **pode ficar parado, com o dinheiro preso, por semanas ou meses** se o preço cair. A regra **não protege o valor do seu capital**.
- **Proteção extrema (padrão −6%):** quando a posição fica mais de 6% abaixo do preço médio, o robô **pausa novas compras** (e continua sem vender no prejuízo). Ajustável na barra lateral; **100 desativa**, e o robô passa a comprar durante a queda, limitado pelo USDT disponível e pelo máximo da posição. O padrão conservador é o recomendado para quem está começando.
- Limites padrão: **11 USDT por entrada** e **60 USDT de posição máxima** (alteráveis no painel e gravados em `configuracoes_locais.json`).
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

## Poeira (resíduos de venda)
A Binance só aceita vender em múltiplos de 0,00001 BTC. Quando um lote é vendido, sobra um resíduo de alguns milésimos de BTC.
O Host chama isso de **poeira**: aparece como uma linha de resumo em *Posição atual*, fica reservada e o Gerente a ignora.
- Faltas **minúsculas** de reserva (menores que 0,00001 BTC) que caibam na poeira são **compensadas automaticamente por ela**, com aviso e registro no livro (máximo de 3 por dia). **Faltas maiores continuam bloqueando.**
- Se quiser converter ou enviar a poeira para fora, use **"Retirar poeira do livro"** (com confirmação) **antes**; senão o Host entende que o BTC sumiu e bloqueia.

## Por que o robô não comprou?
Na *Central dos Robôs* há a linha **"Nova compra agora"**, que mostra o motivo atual: robôs desligados, reserva não validada, Gerente aguardando, proteção extrema, sem espaço na posição, intervalo entre compras ou USDT insuficiente. O contador "Oportunidades COMPRA" conta sinais, e não compras possíveis.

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
- **Ideias futuras** (contribuições bem-vindas): modo de simulação sem dinheiro real; acumulador de poeira (resíduos abaixo do mínimo); suporte a outras corretoras via `ccxt` — cada corretora tem taxas, quantidades mínimas, nomes de parâmetros e históricos diferentes, então exige um adaptador e testes reais por corretora; instalador com Python embutido.

## Testes
```
python tests/rodar_todos.py
```

## Contribuir
Leia o [`CONTRIBUTING.md`](CONTRIBUTING.md). Relatos de uso real (como você opera na sua conta) ajudam muito a achar casos que o robô ainda não conhece.

## Doação (opcional)
O uso é gratuito. Se quiser ajudar, doação voluntária em Bitcoin:
`bc1qg29heq9n8nmvve4mn59strtsjte7zrgl5chakq`

## Licença
[MIT](LICENSE) — uso livre, **sem garantia de qualquer tipo**.
